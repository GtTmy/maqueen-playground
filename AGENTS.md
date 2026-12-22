# Project Rules: maqueen-v3-baremetal-sim

## Architecture
- `src/app_main.c`, `src/maqueen_v3.c`, and `src/matrix_tof.c` MUST NOT include platform headers or `#ifdef SIM`.
- All hardware access MUST go through `include/hal.h`.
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

## Build & Run
- Simulator: `make sim && ./build/sim/maqueen_v3_sim`
- Firmware:  `make fw` (outputs `build/fw/maqueen_v3.hex`)
- Clean:     `make clean`
