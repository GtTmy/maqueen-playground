#ifndef MAQUEEN_V3_H
#define MAQUEEN_V3_H

#include <stdbool.h>
#include <stdint.h>

#define MQ3_I2C_ADDR  0x10U

typedef enum {
    MQ3_MOTOR_LEFT = 0,
    MQ3_MOTOR_RIGHT,
    MQ3_MOTOR_ALL
} mq3_motor_t;

typedef enum {
    MQ3_DIR_FWD = 0,
    MQ3_DIR_REV = 1
} mq3_dir_t;

typedef enum {
    MQ3_SIDE_LEFT = 0,
    MQ3_SIDE_RIGHT,
    MQ3_SIDE_ALL
} mq3_side_t;

typedef enum {
    MQ3_COLOR_OFF    = 0,
    MQ3_COLOR_RED    = 1,
    MQ3_COLOR_GREEN  = 2,
    MQ3_COLOR_YELLOW = 3,
    MQ3_COLOR_BLUE   = 4,
    MQ3_COLOR_PURPLE = 5,
    MQ3_COLOR_CYAN   = 6,
    MQ3_COLOR_WHITE  = 7
} mq3_color_t;

typedef enum {
    MQ3_LINE_L2 = 0,
    MQ3_LINE_L1 = 1,
    MQ3_LINE_M  = 2,
    MQ3_LINE_R1 = 3,
    MQ3_LINE_R2 = 4,
    MQ3_LINE_COUNT
} mq3_line_t;

typedef enum {
    MQ3_SERVO_S1 = 0,
    MQ3_SERVO_S2 = 1,
    MQ3_SERVO_S3 = 2
} mq3_servo_t;

bool mq3_init(void);
void mq3_motor_run(mq3_motor_t motor, mq3_dir_t dir, uint8_t speed);
void mq3_motor_stop(mq3_motor_t motor);
void mq3_headlight_set(mq3_side_t side, mq3_color_t color);
void mq3_servo_set(mq3_servo_t servo, uint8_t angle_deg);

/* 5ch ライントレース（1 = 黒線検知） */
uint8_t  mq3_line_read_mask(void);
bool     mq3_line_is_black(mq3_line_t sensor);
uint16_t mq3_line_read_adc(mq3_line_t sensor);

/* 光強度センサー (0..1023) */
bool     mq3_light_read(uint16_t *left, uint16_t *right);

#endif /* MAQUEEN_V3_H */
