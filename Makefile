BUILD_DIR := build
COMMON_SRCS := $(sort $(wildcard src/*.c) $(wildcard src/drivers/*.c))
HEADERS := $(sort $(wildcard include/*.h) $(wildcard include/drivers/*.h))
INCLUDES := -Iinclude

# --- Host Simulator ---
ifneq ($(wildcard /Library/Developer/CommandLineTools/usr/bin/clang),)
HOST_CC ?= /Library/Developer/CommandLineTools/usr/bin/clang
ifneq ($(wildcard /Library/Developer/CommandLineTools/SDKs/MacOSX.sdk),)
HOST_SYSROOT_FLAGS := -isysroot /Library/Developer/CommandLineTools/SDKs/MacOSX.sdk
endif
else
HOST_CC ?= cc
HOST_SYSROOT_FLAGS :=
endif
HOST_CFLAGS := -std=c11 -Wall -Wextra -O2 -g $(HOST_SYSROOT_FLAGS) $(INCLUDES)
SIM_SRCS := $(COMMON_SRCS) target/sim/hal_sim.c
SIM_BIN := $(BUILD_DIR)/sim/maqueen_v3_sim

# --- Bare-metal nRF52833 (micro:bit V2) ---
ARM_PREFIX ?= arm-none-eabi-
ARM_CC := $(ARM_PREFIX)gcc
ARM_OBJCOPY := $(ARM_PREFIX)objcopy
ARM_SIZE := $(ARM_PREFIX)size

ARM_CFLAGS := -std=c11 -Wall -Wextra -Os -g \
	-mcpu=cortex-m4 -mthumb -mfloat-abi=hard -mfpu=fpv4-sp-d16 \
	-ffreestanding -fno-builtin -fdata-sections -ffunction-sections \
	$(INCLUDES)
ARM_LDFLAGS := -T target/nrf52833/nrf52833.ld -nostdlib -Wl,--gc-sections
FW_SRCS := $(COMMON_SRCS) target/nrf52833/hal_nrf52833.c target/nrf52833/startup.c
FW_ELF := $(BUILD_DIR)/fw/maqueen_v3.elf
FW_HEX := $(BUILD_DIR)/fw/maqueen_v3.hex

.PHONY: all sim fw clean check install-hooks

all: sim

check:
	@python3 scripts/guardrail_check.py --mode full

sim: $(SIM_BIN)

$(SIM_BIN): check $(SIM_SRCS) $(HEADERS)
	@mkdir -p $(dir $@)
	$(HOST_CC) $(HOST_CFLAGS) $(SIM_SRCS) -lm -o $@

fw: $(FW_HEX)

$(FW_ELF): check $(FW_SRCS) $(HEADERS) target/nrf52833/nrf52833.ld
	@mkdir -p $(dir $@)
	$(ARM_CC) $(ARM_CFLAGS) $(FW_SRCS) $(ARM_LDFLAGS) -o $@
	$(ARM_SIZE) $@

$(FW_HEX): $(FW_ELF)
	$(ARM_OBJCOPY) -O ihex $< $@

install-hooks:
	@pre-commit install
	@echo "[Hooks] Installed pre-commit hook via pre-commit framework"

clean:
	rm -rf $(BUILD_DIR)
