# C30D STM32 固件：解除限速版本（unlimited）

来源：`R550_C30D(2.0)_Mini小车STM32源码_GMR编码器_2026.09.21.zip`（WHEELTEC 官方 Keil MDK 工程，STM32F407ZG，FreeRTOS V9，ARMCC 5）。
原版预编译 hex 备份：`backup/WHEELTEC-original.hex`（sha256 见 `backup/SHA256SUMS.txt`）。

- `c30d-stm32-unlimited/`：官方工程原样 + 已打补丁的 `BALANCE/balance.c`
- `backup/`：原厂 `WHEELTEC.hex` 和校验和
- 补丁只改 `BALANCE/balance.c` 一个文件（13 处），其它文件与原版一致。

## 改动内容（BALANCE/balance.c）

| # | 位置 | 原值 | 新值 | 含义 |
|---|---|---|---|---|
| 1 | `Drive_Motor()` `float amplitude=3.5;` | 3.5 m/s | **12.0 m/s** | 车轮目标速度限幅（Vx/Vy/Vz 和三轴逆解后的 MOTOR_x.Target 都按它钳制） |
| 2 | `Limit_Pwm(16700)` | 16700 | **16799** | PWM 限幅（TIM1 ARR=16799，即 100% 占空比） |
| 3 | `Incremental_PI_A/B/C/D` 的 `if(Pwm>±16700)` | ±16700 | **±16799** | 4 个速度环 PI 输出钳制到满量程 |
| 4 | `Turn_Off()` `if(voltage<10 …)` | 10 V | **0 V（等效关闭低压断电）** | 电池低压断电阈值（`EN==0` 和 `Flag_Stop==1` 仍生效） |
| 5 | `Smooth_control()` `step=0.01`（及 PS2 的 0.05） | 0.01/0.05 | **0.6** | 加速斜坡：100 Hz 控制周期下每步 +0.6 m/s → 60 m/s²，等效取消斜坡（原来 1 m/s²；实测 0→0.25 m/s 约 0.29 s 起步） |

## 编译 / 烧录（尚未在纯 GCC 下构建成功，需 Keil 或补 newlib）

官方工程是 **Keil MDK（ARMCC 5，`__asm` 内联汇编在 `SYSTEM/sys/sys.c`，FreeRTOS 为 RVDS 端口）**。
本仓库已加入 `gcc_build/`（`startup_gcc.s` 由 Keil 启动文件转写、`linker.ld` 为 1MB FLASH/128KB RAM），
但 Homebrew `arm-none-eabi-gcc 16.2.0` 无 newlib 头文件，需装带 newlib 的工具链（或直接用 Keil 打开 `USER/WHEELTEC.uvprojx` → Build → `OBJ/WHEELTEC.hex`）。

烧录通道（之前实测）：
- C30D 主板支持**一键串口下载**（USB 数据线，mcuisp，F4 用 76800 波特）或 **SWD**（PA13=SWDIO / PA14=SWCLK / GND，ST‑Link）。
- 车上 `/dev/ttyCH343USB0` 是 STM32 的 USART3（ROS 串口）。之前用 CH343 DTR/RTS 8 种组合没能进 STM32 自举（BOOT0 不由 DTR/RTS 控制），且当时没有 ST‑Link。
- **必须先做好可回滚的整片 Flash 读回备份，再烧录**；没有备份不要刷。
- 烧录后空载检查：上电自检、OLED、三轴方向、`/odom`、`/PowerVoltage`、急停/失能开关（EN）、`Flag_Stop` 仍能停车。

## 风险

- 取消 10 V 低压断电：电池过放可能损坏电池/掉电复位；仍可用使能开关（EN）和软件失能（Flag_Stop）停车。
- amplitude 12 m/s 是远大于电机实际能力的上限（只是不再由固件提前钳制），真实最高速仍受电机/电池/机械限制；PWM 满量程 16799 也是同一性质。
- 加速度斜坡取消后，指令阶跃会直接变成满 PWM 冲击，可能打滑/过流/保护。
- 没有编译出新的 hex 之前，本分支只是**源码修改版**，原厂 hex 未被修改。
