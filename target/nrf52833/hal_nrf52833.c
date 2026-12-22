#include "hal.h"

#define REG32(addr) (*(volatile uint32_t *)(uintptr_t)(addr))

#define GPIO_P0_BASE       0x50000000U
#define GPIO_P1_BASE       0x50000300U
#define GPIO_OUTSET(b)     REG32((b) + 0x508U)
#define GPIO_OUTCLR(b)     REG32((b) + 0x50CU)
#define GPIO_IN(b)         REG32((b) + 0x510U)
#define GPIO_PIN_CNF(b, n) REG32((b) + 0x700U + 4U * (n))

#define TIMER0_BASE        0x40008000U
#define TIMER0_START       REG32(TIMER0_BASE + 0x000U)
#define TIMER0_CLEAR       REG32(TIMER0_BASE + 0x00CU)
#define TIMER0_CAPTURE0    REG32(TIMER0_BASE + 0x040U)
#define TIMER0_MODE        REG32(TIMER0_BASE + 0x504U)
#define TIMER0_BITMODE     REG32(TIMER0_BASE + 0x508U)
#define TIMER0_PRESCALER   REG32(TIMER0_BASE + 0x510U)
#define TIMER0_CC0         REG32(TIMER0_BASE + 0x540U)

#define TWIM0_BASE         0x40003000U
#define TWIM0_STARTRX      REG32(TWIM0_BASE + 0x000U)
#define TWIM0_STARTTX      REG32(TWIM0_BASE + 0x008U)
#define TWIM0_STOP         REG32(TWIM0_BASE + 0x014U)
#define TWIM0_EV_STOPPED   REG32(TWIM0_BASE + 0x104U)
#define TWIM0_EV_ERROR     REG32(TWIM0_BASE + 0x124U)
#define TWIM0_SHORTS       REG32(TWIM0_BASE + 0x200U)
#define TWIM0_ERRORSRC     REG32(TWIM0_BASE + 0x4C4U)
#define TWIM0_ENABLE       REG32(TWIM0_BASE + 0x500U)
#define TWIM0_PSEL_SCL     REG32(TWIM0_BASE + 0x508U)
#define TWIM0_PSEL_SDA     REG32(TWIM0_BASE + 0x50CU)
#define TWIM0_FREQUENCY    REG32(TWIM0_BASE + 0x524U)
#define TWIM0_RXD_PTR      REG32(TWIM0_BASE + 0x534U)
#define TWIM0_RXD_MAXCNT   REG32(TWIM0_BASE + 0x538U)
#define TWIM0_TXD_PTR      REG32(TWIM0_BASE + 0x544U)
#define TWIM0_TXD_MAXCNT   REG32(TWIM0_BASE + 0x548U)
#define TWIM0_ADDRESS      REG32(TWIM0_BASE + 0x588U)

/* 8x8 Matrix ToF (132B) を余裕をもって格納できる EasyDMA バッファ */
static uint8_t i2c_tx_dma[32];
static uint8_t i2c_rx_dma[160];

typedef struct { uint8_t port; uint8_t pin; } nrf_pin_t;
static const nrf_pin_t pin_map[HAL_PIN_COUNT] = {
    [HAL_PIN_P0] = {0, 2},
    [HAL_PIN_P1] = {0, 3},
    [HAL_PIN_P2] = {0, 4},
};

static uint32_t port_base(uint8_t port) {
    return (port == 0U) ? GPIO_P0_BASE : GPIO_P1_BASE;
}

void hal_init(void) {
    TIMER0_MODE = 0U;
    TIMER0_BITMODE = 3U;
    TIMER0_PRESCALER = 4U; /* 1MHz = 1us */
    TIMER0_CLEAR = 1U;
    TIMER0_START = 1U;

    /* External I2C: SCL = P0.26 (P19), SDA = P1.00 (P20) */
    GPIO_PIN_CNF(GPIO_P0_BASE, 26) = 0x0000060CU;
    GPIO_PIN_CNF(GPIO_P1_BASE,  0) = 0x0000060CU;

    TWIM0_ENABLE    = 0U;
    TWIM0_PSEL_SCL  = (0U << 5) | 26U;
    TWIM0_PSEL_SDA  = (1U << 5) | 0U;
    TWIM0_FREQUENCY = 0x01980000U; /* 100 kbps (400 kbps なら 0x06400000U) */
    TWIM0_ENABLE    = 6U;
}

static bool twim_wait_done(void) {
    uint32_t t0 = hal_micros();
    while (!TWIM0_EV_STOPPED && !TWIM0_EV_ERROR) {
        if ((uint32_t)(hal_micros() - t0) > 50000U) { /* 50ms timeout */
            TWIM0_STOP = 1U;
            return false;
        }
    }
    if (TWIM0_EV_ERROR) {
        TWIM0_STOP = 1U;
        while (!TWIM0_EV_STOPPED) {}
        return false;
    }
    return true;
}

bool hal_i2c_write(uint8_t addr, const uint8_t *data, size_t len) {
    if (!data || len == 0U || len > sizeof(i2c_tx_dma)) return false;
    for (size_t i = 0; i < len; i++) i2c_tx_dma[i] = data[i];

    TWIM0_EV_STOPPED = 0U;
    TWIM0_EV_ERROR   = 0U;
    TWIM0_ERRORSRC   = 0xFFFFFFFFU;

    TWIM0_ADDRESS    = addr;
    TWIM0_TXD_PTR    = (uint32_t)(uintptr_t)i2c_tx_dma;
    TWIM0_TXD_MAXCNT = (uint32_t)len;
    TWIM0_SHORTS     = (1U << 9); /* LASTTX_STOP */
    TWIM0_STARTTX    = 1U;
    return twim_wait_done();
}

bool hal_i2c_read(uint8_t addr, uint8_t *data, size_t len) {
    if (!data || len == 0U || len > sizeof(i2c_rx_dma)) return false;

    TWIM0_EV_STOPPED = 0U;
    TWIM0_EV_ERROR   = 0U;
    TWIM0_ERRORSRC   = 0xFFFFFFFFU;

    TWIM0_ADDRESS    = addr;
    TWIM0_RXD_PTR    = (uint32_t)(uintptr_t)i2c_rx_dma;
    TWIM0_RXD_MAXCNT = (uint32_t)len;
    TWIM0_SHORTS     = (1U << 12); /* LASTRX_STOP */
    TWIM0_STARTRX    = 1U;

    if (!twim_wait_done()) return false;
    for (size_t i = 0; i < len; i++) data[i] = i2c_rx_dma[i];
    return true;
}

bool hal_i2c_write_read(uint8_t addr,
                        const uint8_t *tx, size_t tx_len,
                        uint8_t *rx, size_t rx_len) {
    if (!tx || !rx || tx_len == 0U || rx_len == 0U ||
        tx_len > sizeof(i2c_tx_dma) || rx_len > sizeof(i2c_rx_dma)) {
        return false;
    }
    for (size_t i = 0; i < tx_len; i++) i2c_tx_dma[i] = tx[i];

    TWIM0_EV_STOPPED = 0U;
    TWIM0_EV_ERROR   = 0U;
    TWIM0_ERRORSRC   = 0xFFFFFFFFU;

    TWIM0_ADDRESS    = addr;
    TWIM0_TXD_PTR    = (uint32_t)(uintptr_t)i2c_tx_dma;
    TWIM0_TXD_MAXCNT = (uint32_t)tx_len;
    TWIM0_RXD_PTR    = (uint32_t)(uintptr_t)i2c_rx_dma;
    TWIM0_RXD_MAXCNT = (uint32_t)rx_len;
    /* LASTTX_STARTRX (bit 7) + LASTRX_STOP (bit 12) */
    TWIM0_SHORTS     = (1U << 7) | (1U << 12);
    TWIM0_STARTTX    = 1U;

    if (!twim_wait_done()) return false;
    for (size_t i = 0; i < rx_len; i++) rx[i] = i2c_rx_dma[i];
    return true;
}

void hal_gpio_config(hal_pin_t pin, hal_gpio_dir_t dir) {
    nrf_pin_t p = pin_map[pin];
    GPIO_PIN_CNF(port_base(p.port), p.pin) = (dir == HAL_GPIO_OUTPUT) ? 0x03U : 0x00U;
}

void hal_gpio_write(hal_pin_t pin, bool level) {
    nrf_pin_t p = pin_map[pin];
    if (level) GPIO_OUTSET(port_base(p.port)) = (1U << p.pin);
    else       GPIO_OUTCLR(port_base(p.port)) = (1U << p.pin);
}

bool hal_gpio_read(hal_pin_t pin) {
    nrf_pin_t p = pin_map[pin];
    return (GPIO_IN(port_base(p.port)) & (1U << p.pin)) != 0U;
}

uint32_t hal_micros(void) {
    TIMER0_CAPTURE0 = 1U;
    return TIMER0_CC0;
}

uint32_t hal_millis(void) { return hal_micros() / 1000U; }

void hal_delay_us(uint32_t us) {
    uint32_t start = hal_micros();
    while ((uint32_t)(hal_micros() - start) < us) {}
}

void hal_delay_ms(uint32_t ms) {
    for (uint32_t i = 0; i < ms; i++) hal_delay_us(1000U);
}
