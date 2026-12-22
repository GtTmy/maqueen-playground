#include "hal.h"
#include "maqueen_v3.h"
#include "matrix_tof.h"

#include <math.h>
#include <stdio.h>
#include <stdlib.h>

#define PI_D              3.14159265358979323846

/* Maqueen Plus V3 車体パラメータ概算 */
#define WHEEL_BASE_M      0.105   /* Plus 系シャーシの左右タイヤ間隔 */
#define MAX_WHEEL_MPS     0.28
#define SENSOR_FWD_M      0.045   /* 5ch ラインアレイ前方オフセット */
#define TOF_FWD_M         0.060   /* Matrix ToF 搭載位置 */
#define TOF_HFOV_RAD      (60.0 * PI_D / 180.0)

/* 仮想コース：半径 0.40m・線幅 0.024m の円周黒線 */
#define TRACK_RADIUS_M    0.40
#define TRACK_HALF_W_M    0.012

/* 仮想障害物：円柱 (0.0, 0.40), 半径 0.05m */
#define OBS_X_M           0.00
#define OBS_Y_M           0.40
#define OBS_RADIUS_M      0.05

#define SIM_END_TIME_MS   10000U

typedef struct {
    uint64_t time_us;
    double x, y, theta;
    uint8_t motor_dir[2];
    uint8_t motor_pwm[2];
    uint8_t led[2];
    uint8_t servo[3];

    /* 仮想 Matrix ToF 状態 */
    uint8_t  tof_mode;
    uint8_t  tof_last_cmd;
    uint16_t tof_avoid_thresh_mm;

    uint32_t last_log_ms;
} sim_state_t;

static sim_state_t sim;

/* 5ch センサーの横方向配置 [m] (L2, L1, M, R1, R2: +が左) */
static const double line_lat_m[5] = { 0.024, 0.012, 0.0, -0.012, -0.024 };

static double dist_to_track_center(double wx, double wy) {
    return fabs(hypot(wx, wy) - TRACK_RADIUS_M);
}

static void get_line_sensor_pos(int idx, double *px, double *py) {
    double c = cos(sim.theta);
    double s = sin(sim.theta);
    double lat = line_lat_m[idx];
    *px = sim.x + SENSOR_FWD_M * c - lat * s;
    *py = sim.y + SENSOR_FWD_M * s + lat * c;
}

static uint8_t compute_line_mask(void) {
    static const uint8_t bit[5] = {0x10U, 0x08U, 0x04U, 0x02U, 0x01U};
    uint8_t mask = 0;
    for (int i = 0; i < 5; i++) {
        double px, py;
        get_line_sensor_pos(i, &px, &py);
        if (dist_to_track_center(px, py) <= TRACK_HALF_W_M) {
            mask |= bit[i];
        }
    }
    return mask;
}

static uint16_t compute_line_adc(int idx) {
    double px, py;
    get_line_sensor_pos(idx, &px, &py);
    double d = dist_to_track_center(px, py);
    if (d <= TRACK_HALF_W_M) return 120;      /* 黒線上は低反射 */
    if (d >= TRACK_HALF_W_M * 3.0) return 950;
    double ratio = (d - TRACK_HALF_W_M) / (TRACK_HALF_W_M * 2.0);
    return (uint16_t)(120.0 + ratio * 830.0);
}

/* 角度オフセット rel_angle [rad] 方向のレイキャスト距離 [mm] (20..4000) */
static uint16_t raycast_mm(double rel_angle) {
    double ox = sim.x + TOF_FWD_M * cos(sim.theta);
    double oy = sim.y + TOF_FWD_M * sin(sim.theta);
    double ang = sim.theta + rel_angle;
    double dx = cos(ang);
    double dy = sin(ang);

    double fx = ox - OBS_X_M;
    double fy = oy - OBS_Y_M;
    double b = 2.0 * (fx * dx + fy * dy);
    double c = (fx * fx + fy * fy) - (OBS_RADIUS_M * OBS_RADIUS_M);
    double disc = b * b - 4.0 * c;
    if (disc < 0.0) return 4000U;

    double t = (-b - sqrt(disc)) * 0.5;
    if (t < 0.0) return 4000U;
    double mm = t * 1000.0;
    if (mm < 20.0)   return 20U;
    if (mm > 4000.0) return 4000U;
    return (uint16_t)mm;
}

static void compute_tof_sectors(uint16_t *l_mm, uint16_t *f_mm, uint16_t *r_mm, uint8_t *way) {
    uint16_t min_l = 4000, min_f = 4000, min_r = 4000;
    for (int col = 0; col < 8; col++) {
        /* col 0 = 左 (+30deg) .. col 7 = 右 (-30deg) */
        double rel = (0.5 - ((double)col + 0.5) / 8.0) * TOF_HFOV_RAD;
        uint16_t d = raycast_mm(rel);
        if (col <= 2 && d < min_l) min_l = d;
        if (col >= 2 && col <= 5 && d < min_f) min_f = d;
        if (col >= 5 && d < min_r) min_r = d;
    }
    *l_mm = min_l;
    *f_mm = min_f;
    *r_mm = min_r;
    if (min_f >= sim.tof_avoid_thresh_mm) {
        *way = TOF_WAY_STRAIGHT;
    } else {
        *way = (min_l >= min_r) ? TOF_WAY_LEFT : TOF_WAY_RIGHT;
    }
}

static void sim_advance_us(uint32_t dt_us) {
    uint32_t rem = dt_us;
    while (rem > 0U) {
        uint32_t step = (rem > 1000U) ? 1000U : rem;
        double dt = (double)step * 1e-6;

        double vl = ((sim.motor_dir[0] == 0U) ? 1.0 : -1.0) *
                    ((double)sim.motor_pwm[0] / 255.0) * MAX_WHEEL_MPS;
        double vr = ((sim.motor_dir[1] == 0U) ? 1.0 : -1.0) *
                    ((double)sim.motor_pwm[1] / 255.0) * MAX_WHEEL_MPS;

        double v = 0.5 * (vr + vl);
        double omega = (vr - vl) / WHEEL_BASE_M;

        sim.x += v * cos(sim.theta) * dt;
        sim.y += v * sin(sim.theta) * dt;
        sim.theta += omega * dt;

        sim.time_us += step;
        rem -= step;
    }

    uint32_t now_ms = (uint32_t)(sim.time_us / 1000ULL);
    if (now_ms - sim.last_log_ms >= 100U) {
        sim.last_log_ms = now_ms;
        uint16_t l_mm, f_mm, r_mm;
        uint8_t way;
        compute_tof_sectors(&l_mm, &f_mm, &r_mm, &way);
        printf("%u,%.4f,%.4f,%.1f,%u,%u,0x%02X,%u,%u,%u\n",
               now_ms, sim.x, sim.y, sim.theta * (180.0 / PI_D),
               sim.motor_pwm[0], sim.motor_pwm[1],
               compute_line_mask(), l_mm, f_mm, r_mm);
    }

    if (now_ms >= SIM_END_TIME_MS) {
        exit(0);
    }
}

void hal_init(void) {
    sim.time_us = 0;
    sim.x = TRACK_RADIUS_M;
    sim.y = 0.0;
    sim.theta = PI_D * 0.5;
    sim.motor_dir[0] = sim.motor_dir[1] = 0;
    sim.motor_pwm[0] = sim.motor_pwm[1] = 0;
    sim.led[0] = sim.led[1] = 0;
    sim.tof_mode = TOF_MODE_OBSTACLE;
    sim.tof_avoid_thresh_mm = 250;
    sim.last_log_ms = 0;

    printf("time_ms,x_m,y_m,theta_deg,pwm_l,pwm_r,line_mask,tof_l_mm,tof_f_mm,tof_r_mm\n");
}

bool hal_i2c_write(uint8_t addr, const uint8_t *data, size_t len) {
    if (len == 0U || !data) return false;

    if (addr == MQ3_I2C_ADDR) {
        uint8_t reg = data[0];
        if (reg == 0x00U && len >= 3U) { sim.motor_dir[0] = data[1]; sim.motor_pwm[0] = data[2]; }
        else if (reg == 0x02U && len >= 3U) { sim.motor_dir[1] = data[1]; sim.motor_pwm[1] = data[2]; }
        else if (reg == 0x0BU && len >= 2U) { sim.led[0] = data[1]; }
        else if (reg == 0x0CU && len >= 2U) { sim.led[1] = data[1]; }
        else if (reg >= 0x14U && reg <= 0x16U && len >= 2U) { sim.servo[reg - 0x14U] = data[1]; }
        return true;
    }

    if (addr == MATRIX_TOF_DEFAULT_ADDR && len >= 4U && data[0] == MATRIX_TOF_FRAME_HEAD) {
        uint8_t cmd = data[3];
        sim.tof_last_cmd = cmd;
        if (cmd == TOF_CMD_SET_MODE && len >= 5U) {
            sim.tof_mode = data[4];
        } else if (cmd == TOF_CMD_SET_AVOID_DIST && len >= 6U) {
            sim.tof_avoid_thresh_mm = (uint16_t)(((uint16_t)data[4] << 8) | data[5]);
        }
        return true;
    }
    return false;
}

bool hal_i2c_read(uint8_t addr, uint8_t *data, size_t len) {
    if (!data || len == 0U) return false;

    if (addr == MATRIX_TOF_DEFAULT_ADDR) {
        if (sim.tof_last_cmd == TOF_CMD_GET_AVOID_INFO && len >= 11U) {
            uint16_t l_mm, f_mm, r_mm;
            uint8_t way;
            compute_tof_sectors(&l_mm, &f_mm, &r_mm, &way);
            data[0] = MATRIX_TOF_FRAME_HEAD;
            data[1] = 0; data[2] = 8;
            data[3] = TOF_CMD_GET_AVOID_INFO;
            data[4] = (uint8_t)(l_mm >> 8); data[5] = (uint8_t)(l_mm & 0xFFU);
            data[6] = (uint8_t)(f_mm >> 8); data[7] = (uint8_t)(f_mm & 0xFFU);
            data[8] = (uint8_t)(r_mm >> 8); data[9] = (uint8_t)(r_mm & 0xFFU);
            data[10] = way;
            return true;
        }
        if (sim.tof_last_cmd == TOF_CMD_GET_ALL_DATA && len >= 132U) {
            data[0] = MATRIX_TOF_FRAME_HEAD;
            data[1] = 0; data[2] = 129;
            data[3] = TOF_CMD_GET_ALL_DATA;
            for (int r = 0; r < 8; r++) {
                for (int c = 0; c < 8; c++) {
                    double rel = (0.5 - ((double)c + 0.5) / 8.0) * TOF_HFOV_RAD;
                    uint16_t d = raycast_mm(rel);
                    int idx = r * 8 + c;
                    data[4 + idx * 2]     = (uint8_t)(d & 0xFFU);
                    data[4 + idx * 2 + 1] = (uint8_t)(d >> 8);
                }
            }
            return true;
        }
    }
    return false;
}

bool hal_i2c_write_read(uint8_t addr,
                        const uint8_t *tx, size_t tx_len,
                        uint8_t *rx, size_t rx_len) {
    if (addr != MQ3_I2C_ADDR || !tx || tx_len < 1U || !rx) return false;
    uint8_t reg = tx[0];

    if (reg == 0x1DU && rx_len >= 1U) {
        rx[0] = compute_line_mask();
        return true;
    }
    if (reg >= 0x1EU && reg <= 0x26U && ((reg - 0x1EU) % 2U == 0U) && rx_len >= 2U) {
        int idx = 4 - (int)((reg - 0x1EU) / 2U); /* 0x26=L2(0) .. 0x1E=R2(4) */
        uint16_t adc = compute_line_adc(idx);
        rx[0] = (uint8_t)(adc >> 8);
        rx[1] = (uint8_t)(adc & 0xFFU);
        return true;
    }
    if (reg == 0x4EU && rx_len >= 4U) {
        /* 仮想光センサー：固定環境光 512 */
        rx[0] = 0x02; rx[1] = 0x00;
        rx[2] = 0x02; rx[3] = 0x00;
        return true;
    }
    return false;
}

void hal_gpio_config(hal_pin_t pin, hal_gpio_dir_t dir) { (void)pin; (void)dir; }
void hal_gpio_write(hal_pin_t pin, bool level) { (void)pin; (void)level; }
bool hal_gpio_read(hal_pin_t pin) { (void)pin; return false; }

uint32_t hal_micros(void) { return (uint32_t)sim.time_us; }
uint32_t hal_millis(void) { return (uint32_t)(sim.time_us / 1000ULL); }
void hal_delay_us(uint32_t us) { sim_advance_us(us); }
void hal_delay_ms(uint32_t ms) { sim_advance_us(ms * 1000U); }
