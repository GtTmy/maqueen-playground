# Project Rules: maqueen-v3-baremetal-sim

## 3-Layer Architecture & Guardrails (Enforced)
This repository strictly enforces register isolation and HAL protection via:
- `PreToolUse` hook (`.agents/hooks.json` → `scripts/pre_tool_hook.py`)
- Build checks (`Makefile` `check`)
- Git `pre-commit` framework (`.pre-commit-config.yaml` → `scripts/guardrail_check.py`)

Layer rules:
1. **Layer 1 — HAL (`include/hal.h`, `include/hal_*.h`, `target/**`)**:
   - **PROTECTED**: AI must never modify these files (`PreToolUse` always denies). Only humans edit HAL directly.
   - Only layer allowed to access MCU MMIO registers, `volatile`, inline assembly, or platform headers.
2. **Layer 2 — Drivers (`src/maqueen_v3.c`, `src/matrix_tof.c`, `src/drivers/**`, `src/drv_*.c`, matching headers in `include/`)**:
   - May call `include/hal.h` APIs (`hal_i2c_*`, `hal_gpio_*`, `hal_init`, `hal_delay_*`, `hal_millis`, `hal_micros`).
   - MUST NOT touch MCU MMIO registers, integer↔pointer casts, `volatile`, inline asm, pointer-punning unions, local `extern` declarations, hardware `#pragma`/`__attribute__((section|interrupt|naked|isr))`, platform `#ifdef`s (`SIM`, `NRF52*`, `__arm__`, etc.), or OS/vendor `<include>` headers (`<stdio.h>`, `<nrf*.h>`, etc.).
3. **Layer 3 — Application (`src/app_main.c` and all other `src/**` / `include/**` by default)**:
   - Inherits all Layer 2 restrictions.
   - MUST NOT call or reference low-level HAL bus/GPIO/init symbols (`hal_i2c_*`, `hal_gpio_*`, `hal_init`, `HAL_PIN_*`, `HAL_GPIO_*`). Only driver APIs and timing APIs (`hal_delay_ms`, `hal_delay_us`, `hal_millis`, `hal_micros`) are permitted.

Guardrail core (`.agents/hooks.json`, `scripts/pre_tool_hook.py`, `.pre-commit-config.yaml`) MUST NOT be modified by AI. Never use `git commit --no-verify`.

- Target hardware: DFRobot Maqueen Plus V3 (MBT0050) + micro:bit V2 (nRF52833).

## I2C Bus Map (micro:bit V2: SCL = P0.26 / P19, SDA = P1.00 / P20)
1. Maqueen Plus V3 Coprocessor (0x10):
   - 0x00 / 0x02: Motor Left / Right [dir(0:FWD,1:REV), speed(0..255)]
   - 0x0B / 0x0C: RGB Headlight Left / Right (0:OFF,1:RED,2:GREEN,3:YELLOW,4:BLUE,5:PURPLE,6:CYAN,7:WHITE)
   - 0x14..0x16:  Servo S1..S3 [angle(0..180)]
   - 0x1D:        5ch Line bitmask (L2=0x10, L1=0x08, M=0x04, R1=0x02, R2=0x01)
   - 0x26..0x1E:  5ch Line ADC (L2=0x26, L1=0x24, M=0x22, R1=0x20, R2=0x1E, 2B each)
   - 0x4E:        Light sensors L/R (4B: L_hi, L_lo, R_hi, R_lo, range 0..1023)
2. Matrix Laser Ranging Sensor SEN0628 (0x33, selectable 0x30..0x33):
   - Request frame: [0x55, len_hi, len_lo, cmd, args...]
   - NOTE: Verify exact command IDs (`TOF_CMD_*` in `include/matrix_tof.h`) and V3 PID/intersection registers against `DFRobot/DFRobot_MatrixLidar` and `DFRobot/pxt-DFRobot_MaqueenPlus_v20` before flashing real hardware.

## Build & Check
- Verify 3-layer static analysis: `make check`
- Self-test guardrails: `python3 scripts/test_guardrails.py`
- Simulator: `make sim && ./build/sim/maqueen_v3_sim`
- Firmware:  `make fw` (outputs `build/fw/maqueen_v3.hex`)
- Clean:     `make clean`
