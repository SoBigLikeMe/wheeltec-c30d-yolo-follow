# 架构与目录约定

```mermaid
flowchart LR
    Browser[电脑浏览器 :8769] --> Gateway[Ubuntu-F 统一入口]
    Gateway -->|控制台与视频| Tunnel[SSH 转发]
    Gateway -->|/direct/api| Drive[独立 SSH 转发至直驱服务 :12345]
    LAN[局域网浏览器] --> HTTPS[车端 HTTPS :8769]
    HTTPS --> Web
    HTTPS --> Direct[车端直驱服务 :12345]
    Tunnel --> Web[车端 Flask :18769]
    Camera[相机 / 雷达 / 里程计] --> Sensors[ROS 传感器桥 :18767]
    Sensors --> Perception[YOLO / 轨迹关联 / Re-ID]
    Perception --> Session[FollowSession 会话]
    Session --> Motion[FollowMotion 速度规划]
    Motion --> Actuator[执行器桥 :18768]
    Actuator --> Base[ROS 底盘]
    Web --> Session
```

## 模块职责

| 目录 / 模块 | 职责 |
| --- | --- |
| `src/camera_viewer.py` | HTTP 页面和接口、感知与控制循环协调 |
| `src/console_gateway.py` | 电脑端可选的 8769 统一入口，转发原控制台流量，提供直驱页面并校验同源请求、控制权与速度范围。未安装时浏览器直接使用原控制台隧道。 |
| `src/lan_console.py`、`src/drive_session.py` | 在车端已有的 HTTPS 服务中接入统一导航、直驱页面和限定接口。电脑与车端网关共用直驱会话校验逻辑。局域网部署独立于跟随服务的发布包。 |
| `src/follow_session.py` | 人物选择、确认、等待、恢复、停止和会话标识 |
| `src/follow_motion.py` | 车头净距、障碍等待、速度上限和加速度限制 |
| `src/follow_control.py` | 传感器数据结构、人物测距关联和共享控制计算 |
| `src/edge_*.py` | YOLO ONNX 推理、两阶段轨迹关联和 OSNet Re-ID |
| `src/semantic_memory.py`、`src/room_navigation.py` | [房间物体记录](../validation/房间物体记忆.md)、拍摄时刻的 TF 查询和历史方位提示 |
| `src/follow_actuator.py`、`src/follow_sensors.py` | 旧发布布局的兼容入口，转发到 ROS 节点实现 |
| `src/follow_bridges/lab_geometry.py`、`src/lab_mjcf.py` | RGB-D 点投影、SLAM 占据格挤出与 MuJoCo MJCF 环境导出 |
| `src/lingbot_mapping.py`、`src/lingbot_viewer.py` | [LingBot 三维重建](../validation/2026-12-28-LingBot三维重建.md)在电脑 GPU 上运行，从 8769 只读获取录像、相机和定位数据，8772 展示点云 |
| `ros2_ws/src/follow_bridges/` | ROS 相机/雷达读取、速度下发、指令看门狗、电压保护和 HTTP 兼容接口 |
| `ros2_ws/src/follow_bringup/` | 组合 launch、话题名和 HTTP 端口参数 |
| `src/follow_settings.py` | 配置加载及范围校验 |
| `src/runtime_paths.py` | 源码目录与车端发布目录的资源定位 |
| `web/templates/` | Flask 网页模板 |
| `ops/` | 运维与发布，不承载跟随决策 |

## 控制边界

会话状态由车端控制循环更新；网页读取状态不推动跟随决策。关闭页面不取消已启动会话。控制服务启动后进入待机；旧启动请求不能在人工停止后恢复运动。预测框只用于关联，运动需要新的可信观测。

执行器独立执行指令过期停车、电压保护和停止检查。网页所示计划速度、实际下发速度和里程计反馈应分别读取，不能互相替代。

## 仓库与发布目录

源码应用模块保持平铺，ROS 节点实现同时存在于活动 workspace 和 `src/follow_bridges/` 发布兼容目录。发布包沿用已安装小车的平铺应用模块结构：

| 仓库路径 | 发布包 / 车端路径 |
| --- | --- |
| `src/*.py` | `*.py` |
| `src/follow_bridges/*.py` | `follow_bridges/*.py` |
| `config/follow_settings.json` | `follow_settings.json` |
| `config/calibration.json` | `calibration.json` |
| `config/botsort_reid.yaml` | `botsort_reid.yaml` |
| `web/templates/console.html` | `templates/console.html`（共用导航、主题与控件） |
| `web/templates/follow.html` | `templates/follow.html` |
| `web/templates/teleop.html` | `templates/teleop.html` |
| `web/templates/lab_mapper.html` | `templates/lab_mapper.html` |
| `web/templates/expedition.html` | `templates/expedition.html`（建图页的补图演练和实车任务） |
| `web/templates/room.html` | `templates/room.html` |
| `models/osnet_*`、相关许可证 | `models/` 中对应文件 |
| 选定的 `ops/` 文件 | `ops/` 中对应文件 |

电脑端纸团追踪服务独立安装。`ops/install-paper-tracker.sh` 将 `console.html` 和 `paper.html` 一起复制到该服务的 `templates/` 目录。更新共用模板时应同时检查 8769 和 8770 两个入口。

完整白名单在 `ops/build_release.py`。`runtime_paths.py` 同时随 ROS 桥复制到容器，避免配置模块缺少依赖。不要把整个源码仓库直接覆盖到运行目录。ROS 2 包的构建、launch 和资源安装见 [ROS 2 包化运行](ros2-packages.md)。
