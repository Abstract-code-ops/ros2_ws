# linorobot2 ROS2 Navigation Workspace

This workspace contains the `linorobot2` ROS 2 packages and related simulation, description, and navigation stacks used for Nav2-based navigation in a Gazebo warehouse environment.

## Overview

- Purpose: Provide simulation, robot description, and navigation (Nav2) integration for the Linorobot2 platform and cognitive AMR experiments.
- Workspace root: `ros2_ws`
- Primary packages: `linorobot2`, `linorobot2_description`, `linorobot2_gazebo`, `linorobot2_navigation`, `cognitive_amr`, `cognitive_amr_gazebo`

## Prerequisites

- OS: Ubuntu 22.04 LTS
- ROS 2: Humble Hawksbill
- Python 3.10+ (system default on Ubuntu 22.04)
- Recommended: Gazebo Classic

## Quickstart (build & source)

From the workspace root (`ros2_ws`):

```bash
# build
colcon build --symlink-install

# source the overlay (choose your shell)
source install/setup.bash
```

If you're running inside the provided dev container, use the included `start.sh`.

## Running simulation and navigation (examples)

1. Start Gazebo (example):

```bash
# launch the robot + world (example launch name — adapt to your package names)
ros2 launch linorobot2_gazebo world_launch.py
```

2. Launch Nav2 stack on the saved map:

```bash
# example: run the navigation bringup for linorobot2
ros2 launch linorobot2_bringup nav2_bringup_launch.py use_sim_time:=True
```

3. Save the generated map from SLAM:

```bash
ros2 run nav2_map_server map_saver_cli -f ~/maps/warehouse_map
```

Convert the `.pgm` to a viewable `.png` quickly with Python (Pillow):

```bash
python3 - <<'PY'
from PIL import Image
im = Image.open('warehouse_map.pgm')
im.save('warehouse_map.png')
PY
```

## Important Nav2 & ROS2 Notes

- use_sim_time: When running in Gazebo, ensure `use_sim_time:=True` for all nodes or set it consistently in launch parameters to avoid time sync issues.
- AMCL initial pose: When launching navigation on a previously-saved map, provide AMCL with the robot's starting pose (e.g., `initial_pose_x:=0.0`) or publish an `initialpose` message on the appropriate topic. Alternatively, send a `map->odom` transform to align frames.
- Plugin naming: Newer Nav2 versions require plugin names in the `package/PluginClass` format (use `/`, not `::`). Check `navigation.yaml` and other nav2 configs.
- QoS & sensors: Use `rclcpp::SensorDataQoS()` for sensors (lidar, cameras) and review QoS settings for `/odom`, `/map`, and other topics to prevent silent drops.
- TF2 safety: Wrap TF lookups in try/catch to avoid node crashes while waiting for transforms.

## Common troubleshooting

- If AMCL or costmaps are stuck in a loop, verify `yaml_filename` for `map_server` is explicitly set in your Nav2 params.
- If no sensor data arrives in Nav2, check QoS mismatches between publishers and subscribers.

## Useful file locations

- Workspace root: `ros2_ws`
- Source packages: `src/`
- Example package dirs: `src/linorobot2`, `src/linorobot2_gazebo`, `src/linorobot2_navigation`
- Generated install overlay: `install/` (source `install/setup.bash`)

## Development & Contribution

- Follow ROS2 lifecycle rules for nodes (see project coding instructions if adding Nav2 plugins or lifecycle nodes).
- When adding Nav2 plugins implement and export them via `pluginlib` and update `CMakeLists.txt` accordingly.

## Next steps / Tips

- Use Foxglove or RViz with `use_sim_time` to visualize the map, pose, and Nav2 status.
- Automate repeated runs with small scripts in `scripts/` (create if missing) for reproducible launches.
