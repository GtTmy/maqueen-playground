#include "matrix_tof.h"
#include "hal.h"

static uint8_t tof_addr = MATRIX_TOF_DEFAULT_ADDR;

static bool tof_send_req(uint8_t cmd, const uint8_t *args, uint16_t arg_len) {
    if (arg_len > 16U) return false;
    uint8_t tx[4 + 16];
    uint16_t payload_len = (uint16_t)(1U + arg_len);

    tx[0] = MATRIX_TOF_FRAME_HEAD;
    tx[1] = (uint8_t)(payload_len >> 8);
    tx[2] = (uint8_t)(payload_len & 0xFFU);
    tx[3] = cmd;
    for (uint16_t i = 0; i < arg_len; i++) {
        tx[4U + i] = args[i];
    }
    if (!hal_i2c_write(tof_addr, tx, (size_t)(4U + arg_len))) {
        return false;
    }
    hal_delay_ms(10);
    return true;
}

bool tof_init(uint8_t i2c_addr, tof_mode_t mode) {
    tof_addr = i2c_addr;
    uint8_t arg = (uint8_t)mode;
    return tof_send_req(TOF_CMD_SET_MODE, &arg, 1);
}

bool tof_set_obstacle_threshold_mm(uint16_t dist_mm) {
    uint8_t args[2] = {(uint8_t)(dist_mm >> 8), (uint8_t)(dist_mm & 0xFFU)};
    return tof_send_req(TOF_CMD_SET_AVOID_DIST, args, 2);
}

bool tof_get_obstacle(tof_obstacle_t *out) {
    if (!out) return false;
    if (!tof_send_req(TOF_CMD_GET_AVOID_INFO, NULL, 0)) {
        return false;
    }

    /* 応答: [0x55, len_hi, len_lo, cmd, L_hi, L_lo, F_hi, F_lo, R_hi, R_lo, way] */
    uint8_t rx[11] = {0};
    if (!hal_i2c_read(tof_addr, rx, sizeof(rx))) {
        return false;
    }
    if (rx[0] != MATRIX_TOF_FRAME_HEAD || rx[3] != TOF_CMD_GET_AVOID_INFO) {
        return false;
    }
    out->left_mm    = (uint16_t)(((uint16_t)rx[4] << 8) | rx[5]);
    out->front_mm   = (uint16_t)(((uint16_t)rx[6] << 8) | rx[7]);
    out->right_mm   = (uint16_t)(((uint16_t)rx[8] << 8) | rx[9]);
    out->suggestion = (tof_way_t)rx[10];
    return true;
}

bool tof_get_matrix_8x8(uint16_t dist_mm[64]) {
    if (!dist_mm) return false;
    if (!tof_send_req(TOF_CMD_GET_ALL_DATA, NULL, 0)) {
        return false;
    }

    /* 応答: 4B ヘッダ + 64 * 2B (Little-Endian mm) = 132B */
    uint8_t rx[4 + 128];
    if (!hal_i2c_read(tof_addr, rx, sizeof(rx))) {
        return false;
    }
    if (rx[0] != MATRIX_TOF_FRAME_HEAD || rx[3] != TOF_CMD_GET_ALL_DATA) {
        return false;
    }
    for (int i = 0; i < 64; i++) {
        dist_mm[i] = (uint16_t)rx[4 + i * 2] | ((uint16_t)rx[4 + i * 2 + 1] << 8);
    }
    return true;
}
