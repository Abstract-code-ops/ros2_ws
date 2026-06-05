#!/usr/bin/env python3
"""
llm_gateway_node.py
─────────────────────────────────────────────────────────────────────────────
Converts natural-language task requests into structured JSON using an LLM.

Topics:
  SUB  /task_request_raw     std_msgs/String  — raw operator text
  PUB  /task_request_parsed  std_msgs/String  — structured JSON output

Supported backends (set env var):
  CEREBRAS_API_KEY   → uses cerebras/llama-3.3-70b  (fastest, recommended)
  ANTHROPIC_API_KEY  → uses anthropic/claude-sonnet-4-20250514
  OPENAI_API_KEY     → uses openai/gpt-4o-mini
  Neither            → MOCK mode (rule-based matching for demos without key)

  All LLM calls go through litellm — any litellm-supported model string works.
  Override with env var:  LLM_MODEL=groq/llama3-70b-8192

Parsed output schema:
  { "intent": "fetch" | "clarify",
    "product_id": "SKU-XXXX",
        "product_ids": ["SKU-XXXX", "SKU-YYYY"],  // optional for multi-pick
    "quantity": 1,
    "priority": false,
    "raw_input": "...",
    "question": "..."  (only on clarify) }
"""

import json
import logging
import os
import re
import threading

import rclpy
from rclpy.node import Node
from std_msgs.msg import String

from cognitive_amr.warehouse_constants import PRODUCTS

# ── Build product catalogue string for system prompt ─────────────────────
def _build_catalogue() -> str:
    lines = ['Product catalogue (product_id → name):']
    for sku, info in PRODUCTS.items():
        lines.append(f"  {sku}: {info['name']}")
    return '\n'.join(lines)


SYSTEM_PROMPT = f"""You are a warehouse task parser for an autonomous mobile robot.

{_build_catalogue()}

Strict output rules (READ CAREFULLY):

- You MUST output exactly one valid JSON object and NOTHING ELSE. Do not include any
    explanation, headings, markdown, or surrounding text.
- Place this JSON object in the final assistant message content (i.e. the
    `message.content` field). If your system also provides a `reasoning_content` or
    other provider-specific fields, you MAY place chain-of-thought there, but the
    `message.content` field must contain the final JSON only.
- Use valid JSON with double quotes and the exact keys below. Always output all
    keys listed (use `null` for absent/unknown values and an empty list for
    `product_ids` when not applicable).

Output schema (required fields):
    {{
        "intent": "fetch" | "clarify",
        "product_id": "SKU-XXXX" | null,
        "product_ids": ["SKU-XXXX", ...],
        "quantity": 1,            // integer (use 1 when unspecified)
        "priority": false,        // boolean
        "raw_input": "...",     // copy of original input
        "question": null | "..."// set a short clarifying question when intent=clarify
    }}

Behavior rules:
- If you can unambiguously map the operator text to one or more catalogue
    product IDs, set `intent` to "fetch" and fill `product_id` (first match) and
    `product_ids` (all matches). Set `quantity` to the requested count if present
    or 1 if not.
- If multiple catalogue matches are plausible and you need clarification,
    set `intent` to "clarify" and provide a short `question` string. Set
    `product_id` to null and `product_ids` to an array of plausible SKUs.
- `priority` should be true when words like "urgent", "rush", "asap", or
    "priority" appear in the raw input.
- `raw_input` must echo the original operator text exactly.
- Normalize Multiple mentions of the same product to a single SKU (e.g. "get 3 of SKU-0003" → `product_id` = "SKU-0003", `quantity` = 3).

Example valid output (single-line JSON; only the JSON object should be returned):
    {{"intent":"fetch","product_id":"SKU-0003","product_ids":["SKU-0003"],"quantity":3,"priority":false,"raw_input":"get me 3 pcs of Flow Control Valve pls","question":null}}

If you cannot produce a JSON object for any reason, still return a JSON object
with `intent":"clarify"` and a short `question` describing what you need.
"""

MAX_TOKENS = 200


class LLMGatewayNode(Node):

    def __init__(self):
        super().__init__('llm_gateway_node')

        self._log_file_path = os.environ.get(
            'LLM_GATEWAY_LOG_FILE',
            os.path.join(
                os.environ.get('ROS_LOG_DIR', os.path.expanduser('~/.ros/log')),
                'llm_gateway_node.log',
            ),
        )
        os.makedirs(os.path.dirname(self._log_file_path), exist_ok=True)

        self._file_logger = logging.getLogger('cognitive_amr.llm_gateway_node')
        self._file_logger.setLevel(logging.INFO)
        file_handler = logging.FileHandler(self._log_file_path, encoding='utf-8')
        file_handler.setFormatter(
            logging.Formatter('%(asctime)s %(levelname)s %(message)s')
        )
        file_handler.setLevel(logging.INFO)
        self._file_logger.addHandler(file_handler)
        self._file_logger.propagate = False
        self._file_logger.info(f'LLM gateway node log file opened at {self._log_file_path}')

        self._backend = self._detect_backend()
        self._log_info(f"LLM backend: {self._backend}")

        self._sub = self.create_subscription(
            String, '/task_request_raw', self._on_raw, 10)
        self._pub = self.create_publisher(
            String, '/task_request_parsed', 10)

    def _log_info(self, message: str) -> None:
        self.get_logger().info(message)
        self._file_logger.info(message)

    def _log_warning(self, message: str) -> None:
        self.get_logger().warning(message)
        self._file_logger.warning(message)

    def _log_error(self, message: str) -> None:
        self.get_logger().error(message)
        self._file_logger.error(message)

    # ── Backend detection ─────────────────────────────────────────────────

    def _detect_backend(self) -> str:
        # Use 'or' so an empty-string LLM_MODEL falls through to the default
        model_override = os.environ.get('LLM_MODEL', '').strip()
        if os.environ.get('CEREBRAS_API_KEY'):
            return model_override or 'cerebras/zai-glm-4.7'
        if os.environ.get('ANTHROPIC_API_KEY'):
            return model_override or 'anthropic/claude-sonnet-4-20250514'
        if os.environ.get('OPENAI_API_KEY'):
            return model_override or 'openai/gpt-4o-mini'
        return 'mock'

    # ── Inbound raw request ───────────────────────────────────────────────

    def _on_raw(self, msg: String):
        raw = msg.data.strip()
        if not raw:
            return
        self._log_info(f"LLM request: '{raw}'")
        # Parse in background thread to avoid blocking ROS spin
        threading.Thread(target=self._parse_and_publish,
                         args=(raw,), daemon=True).start()

    def _parse_and_publish(self, raw: str):
        try:
            result = self._parse(raw)
        except Exception as e:
            self._log_error(
                f"LLM parse error ({self._backend}): {e} — falling back to mock")
            result = self._parse_mock(raw)

        self._log_info(f"LLM result: {json.dumps(result)}")
        self._pub.publish(String(data=json.dumps(result)))

    # ── Parse dispatch ────────────────────────────────────────────────────

    def _parse(self, raw: str) -> dict:
        if self._backend == 'mock':
            return self._parse_mock(raw)
        return self._parse_litellm(raw)

    # ── LiteLLM backend (covers Cerebras, Anthropic, OpenAI, Groq, …) ────

    def _parse_litellm(self, raw: str) -> dict:
        import litellm   # type: ignore
        response = litellm.completion(
            model=self._backend,
            max_tokens=MAX_TOKENS,
            messages=[
                {'role': 'system', 'content': SYSTEM_PROMPT},
                {'role': 'user',   'content': raw},
            ]
        )

        self._log_info(f'Litellm raw response type={type(response).__name__}')
        self._log_info(f'Litellm raw response repr={repr(response)}')

        text = None
        choices = getattr(response, 'choices', None)
        if choices is None and isinstance(response, dict):
            choices = response.get('choices')

        self._log_info(f'Litellm choices type={type(choices).__name__} count={len(choices) if isinstance(choices, list) else "?"}')

        if isinstance(choices, list) and choices:
            first = choices[0]
            self._log_info(f'Litellm first choice type={type(first).__name__} repr={repr(first)}')
            if first is not None:
                msg_obj = None
                if hasattr(first, 'message'):
                    msg_obj = first.message
                elif isinstance(first, dict):
                    msg_obj = first.get('message')

                if msg_obj is not None:
                    if hasattr(msg_obj, 'content'):
                        text = getattr(msg_obj, 'content', None)
                        if text is not None:
                            self._log_info('Litellm extracted text from message.content')
                    if not text and hasattr(msg_obj, 'reasoning_content'):
                        text = getattr(msg_obj, 'reasoning_content', None)
                        if text is not None:
                            self._log_info('Litellm extracted text from message.reasoning_content')
                    if not text and isinstance(msg_obj, dict):
                        text = msg_obj.get('content') or msg_obj.get('reasoning_content')
                        if text is not None:
                            self._log_info('Litellm extracted text from message dict fallback')

                if not text:
                    if isinstance(first, dict):
                        text = first.get('content') or first.get('reasoning_content')
                        if text is not None:
                            self._log_info('Litellm extracted text from choice dict fallback')
                    elif hasattr(first, 'content'):
                        text = getattr(first, 'content', None)
                        if text is not None:
                            self._log_info('Litellm extracted text from choice.content')
                    elif hasattr(first, 'reasoning_content'):
                        text = getattr(first, 'reasoning_content', None)
                        if text is not None:
                            self._log_info('Litellm extracted text from choice.reasoning_content')

        if not isinstance(text, str):
            text = getattr(response, 'text', None)
            if isinstance(text, str):
                self._log_info('Litellm extracted text from response.text fallback')

        if not isinstance(text, str):
            self._log_error('Litellm response format not understood, failing to extract text')
            raise ValueError('Unexpected litellm response format')

        text = text.strip()
        self._log_info(f'Litellm extracted text: {text!r}')
        return self._extract_json(text, raw)

    # ── Mock backend (no API key needed) ──────────────────────────────────

    def _parse_mock(self, raw: str) -> dict:
        """Rule-based matcher for demos without an LLM API key."""
        raw_lower = raw.lower()

        sku_tokens = re.findall(r'sku-?\d{4}', raw_lower)
        normalized_skus = []
        for token in sku_tokens:
            digits = token.replace('sku', '').replace('-', '')
            normalized_skus.append(f'SKU-{digits}')
        normalized_skus = [s for s in normalized_skus if s in PRODUCTS]
        normalized_skus = list(dict.fromkeys(normalized_skus))

        priority = any(kw in raw_lower for kw in
                       ('urgent', 'rush', 'asap', 'priority', 'express'))

        if len(normalized_skus) > 1:
            return {
                'intent': 'fetch',
                'product_id': normalized_skus[0],
                'product_ids': normalized_skus,
                'quantity': 1,
                'priority': priority,
                'raw_input': raw,
            }

        matches = []
        for sku, info in PRODUCTS.items():
            name_lower = info['name'].lower()
            # Check each word in the product name
            words = [w for w in name_lower.split() if len(w) > 3]
            if any(w in raw_lower for w in words):
                matches.append(sku)
            # Direct SKU match
            if sku.lower() in raw_lower:
                matches = [sku]
                break

        if len(matches) == 1:
            return {'intent': 'fetch', 'product_id': matches[0],
                    'quantity': 1, 'priority': priority, 'raw_input': raw}

        if len(matches) > 1:
            names = ', '.join(
                f"{m} ({PRODUCTS[m]['name']})" for m in matches[:4])
            return {'intent': 'clarify',
                    'question': f"Did you mean: {names}?",
                    'raw_input': raw, 'priority': priority}

        return {'intent': 'clarify',
                'question': "Product not recognised. Please specify a SKU "
                            "or product name from the catalogue.",
                'raw_input': raw, 'priority': priority}

    # ── JSON extractor ────────────────────────────────────────────────────

    @staticmethod
    def _extract_json(text: str, raw: str) -> dict:
        match = re.search(r'\{.*\}', text, re.DOTALL)
        if match:
            try:
                d = json.loads(match.group())
                d.setdefault('raw_input', raw)
                return d
            except json.JSONDecodeError:
                pass
        return {'intent': 'clarify',
                'question': f"Could not parse LLM response: {text[:80]}",
                'raw_input': raw}


def main(args=None):
    rclpy.init(args=args)
    node = LLMGatewayNode()
    rclpy.spin(node)
    rclpy.shutdown()


if __name__ == '__main__':
    main()
