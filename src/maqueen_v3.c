#include "maqueen_v3.h"
#include "hal.h"

#define REG_MOTOR_LEFT    0x00U
#define REG_MOTOR_RIGHT   0x02U
#define REG_LED_LEFT      0x0BU
#define REG_LED_RIGHT     0x0CU
#define REG_SERVO_S1      0x14U
#define REG_LINE_STATE    0x1DU
#define REG_LIGHT_LR      0x4EU /* 78: 4 bytes (L_hi, L_lo, R_hi, R_lo) */

static const uint8_t line_masks[MQ3_LINE_COUNT] = {
    0x10U, /* L2 */
    0x08U, /* L1 */
    0x04U, /* M  */
    0x02U, /* R1 */
    0x01U  /* R2 */
};

static const uint8_t line_adc_regs[MQ3_LINE_COUNT] = {
    0x26U, /* L2 */
    0x24U, /* L1 */
    0x22U, /* M  */
    0x20U, /* R1 */
    0x1EU  /* R2 */
};

bool mq3_init(void) {
    hal_init();

    /* コプロセッサ起動待ち（最大 200ms） */
    uint8_t reg = REG_LINE_STATE;
    uint8_t dummy = 0;
    for (int i = 0; i < 20; i++) {
        if (hal_i2c_write_read(MQ3_I2C_ADDR, &reg, 1, &dummy, 1)) {
            mq3_motor_stop(MQ3_MOTOR_ALL);
            mq3_headlight_set(MQ3_SIDE_ALL, MQ3_COLOR_OFF);
            return true;
        }
        hal_delay_ms(10);
    }
    return false;
}

void mq3_motor_run(mq3_motor_t motor, mq3_dir_t dir, uint8_t speed) {
    uint8_t buf[3] = {0, (uint8_t)dir, speed};
    if (motor == MQ3_MOTOR_LEFT || motor == MQ3_MOTOR_ALL) {
        buf[0] = REG_MOTOR_LEFT;
        hal_i2c_write(MQ3_I2C_ADDR, buf, sizeof(buf));
    }
    if (motor == MQ3_MOTOR_RIGHT || motor == MQ3_MOTOR_ALL) {
        buf[0] = REG_MOTOR_RIGHT;
        hal_i2c_write(MQ3_I2C_ADDR, buf, sizeof(buf));
    }
}

void mq3_motor_stop(mq3_motor_t motor) {
    mq3_motor_run(motor, MQ3_DIR_FWD, 0);
}

void mq3_headlight_set(mq3_side_t side, mq3_color_t color) {
    uint8_t buf[2] = {0, (uint8_t)color};
    if (side == MQ3_SIDE_LEFT || side == MQ3_SIDE_ALL) {
        buf[0] = REG_LED_LEFT;
        hal_i2c_write(MQ3_I2C_ADDR, buf, sizeof(buf));
    }
    if (side == MQ3_SIDE_RIGHT || side == MQ3_SIDE_ALL) {
        buf[0] = REG_LED_RIGHT;
        hal_i2c_write(MQ3_I2C_ADDR, buf, sizeof(buf));
    }
}

void mq3_servo_set(mq3_servo_t servo, uint8_t angle_deg) {
    if (angle_deg > 180U) angle_deg = 180U;
    uint8_t buf[2] = {(uint8_t)(REG_SERVO_S1 + (uint8_t)servo), angle_deg};
    hal_i2c_write(MQ3_I2C_ADDR, buf, sizeof(buf));
}

uint8_t mq3_line_read_mask(void) {
    uint8_t reg = REG_LINE_STATE;
    uint8_t val = 0;
    if (!hal_i2c_write_read(MQ3_I2C_ADDR, &reg, 1, &val, 1)) {
        return 0;
    }
    return val & 0x1FU;
}

bool mq3_line_is_black(mq3_line_t sensor) {
    if (sensor >= MQ3_LINE_COUNT) return false;
    return (mq3_line_read_mask() & line_masks[sensor]) != 0U;
}

uint16_t mq3_line_read_adc(mq3_line_t sensor) {
    if (sensor >= MQ3_LINE_COUNT) return 0;
    uint8_t reg = line_adc_regs[sensor];
    uint8_t rx[2] = {0, 0};
    if (!hal_i2c_write_read(MQ3_I2C_ADDR, &reg, 1, rx, 2)) {
        return 0;
    }
    return (uint16_t)(((uint16_t)rx[0] << 8) | rx[1]);
}

bool mq3_light_read(uint16_t *left, uint16_t *right) {
    uint8_t reg = REG_LIGHT_LR;
    uint8_t rx[4] = {0};
    if (!hal_i2c_write_read(MQ3_I2C_ADDR, &reg, 1, rx, sizeof(rx))) {
        return false;
    }
    if (left)  *left  = (uint16_t)(((uint16_t)rx[0] << 8) | rx[1]);
    if (right) *right = (uint16_t)(((uint16_t)rx[2] << 8) | rx[3]);
    return true;
}
