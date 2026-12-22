#ifndef MATRIX_TOF_H
#define MATRIX_TOF_H

#include <stdbool.h>
#include <stdint.h>

#define MATRIX_TOF_DEFAULT_ADDR  0x33U
#define MATRIX_TOF_FRAME_HEAD    0x55U

/* TODO(実機照合): DFRobot_MatrixLidar.h の実コマンド ID と一致させる */
#define TOF_CMD_SET_MODE         0x01U
#define TOF_CMD_GET_ALL_DATA     0x02U
#define TOF_CMD_SET_AVOID_DIST   0x04U
#define TOF_CMD_GET_AVOID_INFO   0x05U

typedef enum {
    TOF_MODE_OBSTACLE = 4, /* 障害物回避モード（左/前/右 + 推奨方向） */
    TOF_MODE_MATRIX   = 8  /* 8x8 (64点) 距離マトリックス */
} tof_mode_t;

typedef enum {
    TOF_WAY_NONE     = 0,
    TOF_WAY_LEFT     = 1,
    TOF_WAY_RIGHT    = 2,
    TOF_WAY_STRAIGHT = 3
} tof_way_t;

typedef struct {
    uint16_t left_mm;
    uint16_t front_mm;
    uint16_t right_mm;
    tof_way_t suggestion;
} tof_obstacle_t;

bool tof_init(uint8_t i2c_addr, tof_mode_t mode);
bool tof_set_obstacle_threshold_mm(uint16_t dist_mm);
bool tof_get_obstacle(tof_obstacle_t *out);
bool tof_get_matrix_8x8(uint16_t dist_mm[64]);

#endif /* MATRIX_TOF_H */
