#ifndef HAL_H
#define HAL_H

#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

typedef enum {
    HAL_PIN_P0 = 0,
    HAL_PIN_P1,
    HAL_PIN_P2,
    HAL_PIN_COUNT
} hal_pin_t;

typedef enum {
    HAL_GPIO_INPUT = 0,
    HAL_GPIO_OUTPUT
} hal_gpio_dir_t;

void hal_init(void);

/* I2C (7-bit slave address) */
bool hal_i2c_write(uint8_t addr, const uint8_t *data, size_t len);
bool hal_i2c_read(uint8_t addr, uint8_t *data, size_t len);
bool hal_i2c_write_read(uint8_t addr,
                        const uint8_t *tx, size_t tx_len,
                        uint8_t *rx, size_t rx_len);

/* Optional extension GPIO */
void hal_gpio_config(hal_pin_t pin, hal_gpio_dir_t dir);
void hal_gpio_write(hal_pin_t pin, bool level);
bool hal_gpio_read(hal_pin_t pin);

/* Timer */
uint32_t hal_micros(void);
uint32_t hal_millis(void);
void hal_delay_us(uint32_t us);
void hal_delay_ms(uint32_t ms);

#endif /* HAL_H */
