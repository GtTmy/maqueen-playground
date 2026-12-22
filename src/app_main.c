#include "hal.h"
#include "maqueen_v3.h"
#include "matrix_tof.h"

static uint8_t clamp_pwm(int v) {
    if (v < 0) return 0;
    if (v > 255) return 255;
    return (uint8_t)v;
}

int main(void) {
    mq3_init();
    tof_init(MATRIX_TOF_DEFAULT_ADDR, TOF_MODE_OBSTACLE);
    tof_set_obstacle_threshold_mm(200);

    static const int weights[MQ3_LINE_COUNT] = {-2, -1, 0, 1, 2};
    static const uint8_t masks[MQ3_LINE_COUNT] = {0x10U, 0x08U, 0x04U, 0x02U, 0x01U};

    while (1) {
        tof_obstacle_t obs;
        if (tof_get_obstacle(&obs) && obs.front_mm < 200U) {
            mq3_motor_stop(MQ3_MOTOR_ALL);
            mq3_headlight_set(MQ3_SIDE_ALL, MQ3_COLOR_RED);
            hal_delay_ms(30);
            continue;
        }

        uint8_t mask = mq3_line_read_mask();
        int weighted_sum = 0;
        int active_cnt = 0;

        for (int i = 0; i < MQ3_LINE_COUNT; i++) {
            if ((mask & masks[i]) != 0U) {
                weighted_sum += weights[i];
                active_cnt++;
            }
        }

        if (active_cnt == 0) {
            /* ラインロスト：黄色点灯で旋回探索 */
            mq3_headlight_set(MQ3_SIDE_ALL, MQ3_COLOR_YELLOW);
            mq3_motor_run(MQ3_MOTOR_LEFT,  MQ3_DIR_FWD, 70);
            mq3_motor_run(MQ3_MOTOR_RIGHT, MQ3_DIR_REV, 70);
        } else {
            /* 重み平均誤差 (-200..+200) による比例ステアリング */
            int err = (weighted_sum * 100) / active_cnt;
            int base = 130;
            int turn = (err * 45) / 100;

            mq3_motor_run(MQ3_MOTOR_LEFT,  MQ3_DIR_FWD, clamp_pwm(base + turn));
            mq3_motor_run(MQ3_MOTOR_RIGHT, MQ3_DIR_FWD, clamp_pwm(base - turn));

            if (err < -40) {
                mq3_headlight_set(MQ3_SIDE_LEFT,  MQ3_COLOR_CYAN);
                mq3_headlight_set(MQ3_SIDE_RIGHT, MQ3_COLOR_OFF);
            } else if (err > 40) {
                mq3_headlight_set(MQ3_SIDE_LEFT,  MQ3_COLOR_OFF);
                mq3_headlight_set(MQ3_SIDE_RIGHT, MQ3_COLOR_CYAN);
            } else {
                mq3_headlight_set(MQ3_SIDE_ALL, MQ3_COLOR_GREEN);
            }
        }

        hal_delay_ms(20);
    }
}
