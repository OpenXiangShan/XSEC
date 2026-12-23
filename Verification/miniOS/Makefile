TARGET := minios
BUILD_DIR ?= build/$(VM_MODE)-$(CPUS)

# Toolchain
RISCV      ?= /nfs/home/maochenxi/backup/riscv/bin
CROSS      ?= riscv64-unknown-linux-gnu-
TOOLPREFIX ?= $(RISCV)/$(CROSS)

CC      := $(TOOLPREFIX)gcc
OBJCOPY := $(TOOLPREFIX)objcopy
OBJDUMP := $(TOOLPREFIX)objdump
HOSTCC  ?= cc

# Platform defaults
ISA  ?= rv64gc
ABI  ?= lp64d
CPUS ?= 4
MEM  ?= 128
VM_MODE ?= sv39

VALID_VM_MODES := sv39 sv48 sv57
ifeq ($(filter $(VM_MODE),$(VALID_VM_MODES)),)
$(error VM_MODE must be one of: $(VALID_VM_MODES))
endif

ifeq ($(VM_MODE),sv39)
VM_MODE_CFLAG := -DCONFIG_USE_SV39
else ifeq ($(VM_MODE),sv48)
VM_MODE_CFLAG := -DCONFIG_USE_SV48
else ifeq ($(VM_MODE),sv57)
VM_MODE_CFLAG := -DCONFIG_USE_SV57
endif

SPIKE      ?= /nfs/home/yanyusong/riscv-isa-sim/build/spike
SPIKEFLAGS ?= --isa=$(ISA) -p$(CPUS) -m$(MEM)

QEMU      ?= /nfs/home/yanyusong/qemu/build/qemu-system-riscv64
QEMUFLAGS ?= -machine virt -bios none -display none -monitor none -serial stdio
QEMUFLAGS += -smp $(CPUS) -m $(MEM)M
QEMUFLAGS += -drive file=$(QEMU_FS_IMG),if=none,format=raw,id=fs0
QEMUFLAGS += -device virtio-blk-device,drive=fs0
NEMU_HOME ?= /nfs/home/yanyusong/NEMU
NEMU      ?= $(NEMU_HOME)/build/riscv64-nemu-interpreter
NEMUFLAGS ?= -b --log=/dev/null
NEMU_TIMEOUT ?= 1800
QEMU_TIMEOUT ?= 180
SPIKE_TIMEOUT ?= 1800
PASS_SENTINEL ?= init: all tests passed

COMMON_SRCS := entry.S trampoline.S kernelvec.S main.c kprintf.c mem.c kalloc.c vm.c proc.c spinlock.c sleeplock.c swtch.S fs.c file.c pipe.c syscall.c trap.c
SPIKE_SRCS  := $(COMMON_SRCS) platform_spike.c block_spike_htif.c
QEMU_SRCS   := $(COMMON_SRCS) platform_qemu.c block_virtio.c
XIANGSHAN_SRCS := $(COMMON_SRCS) platform_xiangshan.c block_ramdisk.c
NEMU_SRCS := $(COMMON_SRCS) platform_nemu.c block_ramdisk.c

SPIKE_OBJS := $(addprefix $(BUILD_DIR)/,$(patsubst %.c,%.spike.o,$(patsubst %.S,%.spike.o,$(SPIKE_SRCS))))
QEMU_OBJS  := $(addprefix $(BUILD_DIR)/,$(patsubst %.c,%.qemu.o,$(patsubst %.S,%.qemu.o,$(QEMU_SRCS))))
XIANGSHAN_OBJS := $(addprefix $(BUILD_DIR)/,$(patsubst %.c,%.xiangshan.o,$(patsubst %.S,%.xiangshan.o,$(XIANGSHAN_SRCS))))
NEMU_OBJS := $(addprefix $(BUILD_DIR)/,$(patsubst %.c,%.nemu.o,$(patsubst %.S,%.nemu.o,$(NEMU_SRCS))))

SPIKE_ELF := $(BUILD_DIR)/$(TARGET).spike.elf
QEMU_ELF  := $(BUILD_DIR)/$(TARGET).qemu.elf
XIANGSHAN_ELF := $(BUILD_DIR)/$(TARGET).xiangshan.elf
NEMU_ELF := $(BUILD_DIR)/$(TARGET).nemu.elf
SPIKE_ASM := $(BUILD_DIR)/$(TARGET).spike.asm
QEMU_ASM  := $(BUILD_DIR)/$(TARGET).qemu.asm
XIANGSHAN_ASM := $(BUILD_DIR)/$(TARGET).xiangshan.asm
NEMU_ASM := $(BUILD_DIR)/$(TARGET).nemu.asm
SPIKE_FS_IMG := $(BUILD_DIR)/fs.spike.img
QEMU_FS_IMG  := $(BUILD_DIR)/fs.qemu.img
XIANGSHAN_FS_IMG := $(BUILD_DIR)/fs.img
XIANGSHAN_FS_OBJ := $(BUILD_DIR)/fs.img.o
MKFS      := $(BUILD_DIR)/mkfs

USER_PROGS := init sh ls cat wc hello runall fstest fswritetest fspersistcheck cwdtest cwd_exec_check createtest fdtest forktest memtest mmaptest vmstress proctest intertest pipetest pipestress pipemc multicoretest multicore_child mcstress mcstress_child child proc_exec_ok proc_exec_chain proc_exec_fail proc_exec_once inter_exec_heap inter_exec_stack inter_exec_failmix isatest/rvi_arith isatest/rvi_loadstore isatest/rva_sc isatest/rva_stress isatest/rvf_fp isatest/rvd_fp
USER_BINS  := $(addprefix $(BUILD_DIR)/user/,$(USER_PROGS))
USER_ASMS  := $(addsuffix .asm,$(USER_BINS))
USER_OBJS  := $(addsuffix .o,$(USER_BINS))
USER_COMMON := $(BUILD_DIR)/user/usys.o $(BUILD_DIR)/user/ulib.o $(BUILD_DIR)/user/uprintf.o

FS_TEST_DIR := fsfiles
FS_TEST_FILES := \
	$(FS_TEST_DIR)/small16.txt \
	$(FS_TEST_DIR)/block512.txt \
	$(FS_TEST_DIR)/block1024.txt \
	$(FS_TEST_DIR)/block4096.txt \
	$(FS_TEST_DIR)/block8192.txt \
	$(FS_TEST_DIR)/nested/deep/leaf.txt \
	$(FS_TEST_DIR)/nested/write.txt

BASE_CFLAGS := -Wall -Wextra -O2 -g
BASE_CFLAGS += -ffreestanding -fno-common -fno-pic -fno-pie
BASE_CFLAGS += -mcmodel=medany -march=$(ISA) -mabi=$(ABI)
BASE_CFLAGS += -nostdlib -nostartfiles -I.
BASE_CFLAGS += -MMD -MP
CFLAGS := $(BASE_CFLAGS) -DNCPU=$(CPUS) $(VM_MODE_CFLAG)
SPIKE_CFLAGS := $(CFLAGS) -DMINIOS_SPIKE_FS_IMAGE_PATH=\"$(SPIKE_FS_IMG)\"
XIANGSHAN_CFLAGS := $(CFLAGS) -DMINIOS_PHYSMEM_MB=16 -DNPROC=128 -DNINODE=64 -DNFILE=256
NEMU_CFLAGS := $(BASE_CFLAGS) -DNCPU=1 $(VM_MODE_CFLAG) -DMINIOS_PHYSMEM_MB=16 -DNPROC=128 -DNINODE=64 -DNFILE=256

USER_CFLAGS := $(CFLAGS)
USER_LDFLAGS := -T user/user.ld -nostdlib -nostartfiles -Wl,--build-id=none

LDFLAGS := -T link.ld -nostdlib -nostartfiles -Wl,--build-id=none

.PHONY: all clean spike spike-pass spike-shell qemu qemu-pass qemu-shell spike-dump qemu-dump nemu nemu-pass nemu-dump xiangshan xiangshan-pass xiangshan-dump fs user
.SECONDARY: $(USER_BINS) $(USER_ASMS) $(addsuffix .elf,$(USER_BINS)) $(USER_OBJS) $(USER_COMMON) $(BUILD_DIR)/user/start.o $(FS_TEST_FILES) $(XIANGSHAN_FS_OBJ)

all: $(SPIKE_ELF) $(QEMU_ELF) $(XIANGSHAN_ELF) $(NEMU_ELF) $(SPIKE_FS_IMG) $(QEMU_FS_IMG) $(XIANGSHAN_FS_IMG) $(USER_ASMS)

$(BUILD_DIR):
	mkdir -p $@

$(BUILD_DIR)/user:
	mkdir -p $@

$(BUILD_DIR)/user/isatest:
	mkdir -p $@

$(SPIKE_ELF): $(SPIKE_OBJS) $(SPIKE_FS_IMG) link.ld | $(BUILD_DIR)
	$(CC) $(CFLAGS) $(LDFLAGS) -o $@ $(SPIKE_OBJS)
	$(OBJDUMP) -S $@ > $(SPIKE_ASM)

$(QEMU_ELF): $(QEMU_OBJS) link.ld | $(BUILD_DIR)
	$(CC) $(CFLAGS) $(LDFLAGS) -o $@ $(QEMU_OBJS)
	$(OBJDUMP) -S $@ > $(QEMU_ASM)

$(XIANGSHAN_ELF): $(XIANGSHAN_OBJS) $(XIANGSHAN_FS_OBJ) link.ld | $(BUILD_DIR)
	$(CC) $(CFLAGS) $(LDFLAGS) -o $@ $(XIANGSHAN_OBJS) $(XIANGSHAN_FS_OBJ)
	$(OBJDUMP) -S $@ > $(XIANGSHAN_ASM)

$(NEMU_ELF): $(NEMU_OBJS) $(XIANGSHAN_FS_OBJ) link.ld | $(BUILD_DIR)
	$(CC) $(NEMU_CFLAGS) $(LDFLAGS) -o $@ $(NEMU_OBJS) $(XIANGSHAN_FS_OBJ)
	$(OBJDUMP) -S $@ > $(NEMU_ASM)

$(SPIKE_ASM): $(SPIKE_ELF)
	$(OBJDUMP) -S $< > $@

$(QEMU_ASM): $(QEMU_ELF)
	$(OBJDUMP) -S $< > $@

$(XIANGSHAN_ASM): $(XIANGSHAN_ELF)
	$(OBJDUMP) -S $< > $@

$(NEMU_ASM): $(NEMU_ELF)
	$(OBJDUMP) -S $< > $@

$(MKFS): mkfs.c | $(BUILD_DIR)
	$(HOSTCC) -Wall -Wextra -O2 -g -o $@ $<

$(SPIKE_FS_IMG): $(MKFS) $(USER_BINS) $(FS_TEST_FILES) | $(BUILD_DIR)
	$(MKFS) $@ $(USER_BINS) $(FS_TEST_FILES)

$(QEMU_FS_IMG): $(MKFS) $(USER_BINS) $(FS_TEST_FILES) | $(BUILD_DIR)
	$(MKFS) $@ $(USER_BINS) $(FS_TEST_FILES)

$(XIANGSHAN_FS_IMG): $(MKFS) $(USER_BINS) $(FS_TEST_FILES) | $(BUILD_DIR)
	$(MKFS) $@ $(USER_BINS) $(FS_TEST_FILES)

$(XIANGSHAN_FS_OBJ): $(XIANGSHAN_FS_IMG) | $(BUILD_DIR)
	$(TOOLPREFIX)ld -r -b binary -o $@ $<
	$(TOOLPREFIX)objcopy \
		--redefine-sym _binary_$(subst -,_,$(subst .,_,$(subst /,_,$<)))_start=_binary_build_fs_img_start \
		--redefine-sym _binary_$(subst -,_,$(subst .,_,$(subst /,_,$<)))_end=_binary_build_fs_img_end \
		--redefine-sym _binary_$(subst -,_,$(subst .,_,$(subst /,_,$<)))_size=_binary_build_fs_img_size \
		$@

fs: $(SPIKE_FS_IMG) $(QEMU_FS_IMG) $(XIANGSHAN_FS_IMG)
user: $(USER_BINS) $(USER_ASMS)

$(BUILD_DIR)/%.spike.o: %.c | $(BUILD_DIR)
	$(CC) $(SPIKE_CFLAGS) -DPLATFORM_SPIKE -c -o $@ $<

$(BUILD_DIR)/%.spike.o: %.S | $(BUILD_DIR)
	$(CC) $(SPIKE_CFLAGS) -DPLATFORM_SPIKE -c -o $@ $<

$(BUILD_DIR)/%.qemu.o: %.c | $(BUILD_DIR)
	$(CC) $(CFLAGS) -DPLATFORM_QEMU -c -o $@ $<

$(BUILD_DIR)/%.qemu.o: %.S | $(BUILD_DIR)
	$(CC) $(CFLAGS) -DPLATFORM_QEMU -c -o $@ $<

$(BUILD_DIR)/%.xiangshan.o: %.c | $(BUILD_DIR)
	$(CC) $(XIANGSHAN_CFLAGS) -DPLATFORM_XIANGSHAN -c -o $@ $<

$(BUILD_DIR)/%.xiangshan.o: %.S | $(BUILD_DIR)
	$(CC) $(XIANGSHAN_CFLAGS) -DPLATFORM_XIANGSHAN -c -o $@ $<

$(BUILD_DIR)/%.nemu.o: %.c | $(BUILD_DIR)
	$(CC) $(NEMU_CFLAGS) -DPLATFORM_NEMU -c -o $@ $<

$(BUILD_DIR)/%.nemu.o: %.S | $(BUILD_DIR)
	$(CC) $(NEMU_CFLAGS) -DPLATFORM_NEMU -c -o $@ $<

$(BUILD_DIR)/user/isatest/rvi_arith.o: user/isatest/rvi_arith.c | $(BUILD_DIR)/user $(BUILD_DIR)/user/isatest
	$(CC) $(USER_CFLAGS) -O0 -c -o $@ $<

$(BUILD_DIR)/user/isatest/rvi_loadstore.o: user/isatest/rvi_loadstore.c | $(BUILD_DIR)/user $(BUILD_DIR)/user/isatest
	$(CC) $(USER_CFLAGS) -O0 -c -o $@ $<

$(BUILD_DIR)/user/isatest/rva_sc.o: user/isatest/rva_sc.c | $(BUILD_DIR)/user $(BUILD_DIR)/user/isatest
	$(CC) $(USER_CFLAGS) -O0 -c -o $@ $<

$(BUILD_DIR)/user/isatest/rva_stress.o: user/isatest/rva_stress.c | $(BUILD_DIR)/user $(BUILD_DIR)/user/isatest
	$(CC) $(USER_CFLAGS) -O0 -c -o $@ $<

$(BUILD_DIR)/user/isatest/rvf_fp.o: user/isatest/rvf_fp.c | $(BUILD_DIR)/user $(BUILD_DIR)/user/isatest
	$(CC) $(USER_CFLAGS) -O0 -c -o $@ $<

$(BUILD_DIR)/user/isatest/rvd_fp.o: user/isatest/rvd_fp.c | $(BUILD_DIR)/user $(BUILD_DIR)/user/isatest
	$(CC) $(USER_CFLAGS) -O0 -c -o $@ $<

$(BUILD_DIR)/user/%.o: user/%.c | $(BUILD_DIR)/user $(BUILD_DIR)/user/isatest
	$(CC) $(USER_CFLAGS) -c -o $@ $<

$(BUILD_DIR)/user/%.o: user/%.S | $(BUILD_DIR)/user $(BUILD_DIR)/user/isatest
	$(CC) $(USER_CFLAGS) -c -o $@ $<

$(BUILD_DIR)/user/%.elf: $(BUILD_DIR)/user/%.o $(BUILD_DIR)/user/start.o $(USER_COMMON) user/user.ld | $(BUILD_DIR)/user $(BUILD_DIR)/user/isatest
	$(CC) $(USER_CFLAGS) $(USER_LDFLAGS) -o $@ $(BUILD_DIR)/user/start.o $(BUILD_DIR)/user/$*.o $(USER_COMMON)

$(BUILD_DIR)/user/mcstress.o: user/multicore_stresstest.c | $(BUILD_DIR)/user
	$(CC) $(USER_CFLAGS) -c -o $@ $<

$(BUILD_DIR)/user/mcstress_child.o: user/multicore_stress_child.c | $(BUILD_DIR)/user
	$(CC) $(USER_CFLAGS) -c -o $@ $<

$(BUILD_DIR)/user/%: $(BUILD_DIR)/user/%.elf | $(BUILD_DIR)/user $(BUILD_DIR)/user/isatest
	$(OBJCOPY) -O binary $< $@

$(BUILD_DIR)/user/%.asm: $(BUILD_DIR)/user/%.elf | $(BUILD_DIR)/user $(BUILD_DIR)/user/isatest
	$(OBJDUMP) -S $< > $@

$(BUILD_DIR)/$(TARGET).spike.bin: $(SPIKE_ELF)
	$(OBJCOPY) -O binary $< $@

$(BUILD_DIR)/$(TARGET).qemu.bin: $(QEMU_ELF)
	$(OBJCOPY) -O binary $< $@

$(BUILD_DIR)/$(TARGET).xiangshan.bin: $(XIANGSHAN_ELF)
	$(OBJCOPY) -O binary $< $@

$(BUILD_DIR)/$(TARGET).nemu.bin: $(NEMU_ELF)
	$(OBJCOPY) -O binary $< $@

spike-dump: $(SPIKE_ASM)

qemu-dump: $(QEMU_ASM)

xiangshan-dump: $(XIANGSHAN_ASM)

nemu-dump: $(NEMU_ASM)

spike: $(SPIKE_ELF) $(SPIKE_FS_IMG)
	$(SPIKE) $(SPIKEFLAGS) $<

spike-pass: $(SPIKE_ELF) $(SPIKE_FS_IMG)
	@printf 'SPIKE: %s\n' "$(SPIKE) $(SPIKEFLAGS) $<"
	@fifo="$(BUILD_DIR)/.spike.fifo"; \
	pass="$(BUILD_DIR)/.spike.pass"; \
	timedout="$(BUILD_DIR)/.spike.timeout"; \
	rm -f "$$fifo" "$$pass" "$$timedout"; \
	mkfifo "$$fifo"; \
	$(SPIKE) $(SPIKEFLAGS) $< > "$$fifo" 2>&1 & \
	pid=$$!; \
	if [ "$(SPIKE_TIMEOUT)" != "0" ]; then \
		(sleep "$(SPIKE_TIMEOUT)"; \
		 if kill -0 $$pid 2>/dev/null && [ ! -f "$$pass" ]; then \
			touch "$$timedout"; \
			kill $$pid 2>/dev/null; \
		 fi) & \
		watchdog=$$!; \
	else \
		watchdog=""; \
	fi; \
	while IFS= read -r line; do \
		printf '%s\n' "$$line"; \
		case "$$line" in \
			*"$(PASS_SENTINEL)"*) touch "$$pass"; kill $$pid 2>/dev/null; break ;; \
		esac; \
	done < "$$fifo"; \
	wait $$pid; rc=$$?; \
	if [ -n "$$watchdog" ]; then kill $$watchdog 2>/dev/null; wait $$watchdog 2>/dev/null; fi; \
	rm -f "$$fifo"; \
	if [ -f "$$pass" ]; then \
		rm -f "$$pass" "$$timedout"; \
		printf '\033[32mSPIKE: PASS\033[0m\n'; \
		exit 0; \
	fi; \
	if [ -f "$$timedout" ]; then \
		rm -f "$$timedout"; \
		printf 'SPIKE: FAIL (timeout waiting for %s)\n' "$(PASS_SENTINEL)"; \
		exit 1; \
	fi; \
	printf 'SPIKE: FAIL (exit %d before %s)\n' "$$rc" "$(PASS_SENTINEL)"; \
	exit $$rc

spike-shell: spike

qemu: $(QEMU_ELF) $(QEMU_FS_IMG)
	$(QEMU) $(QEMUFLAGS) -kernel $<

qemu-pass: $(QEMU_ELF) $(QEMU_FS_IMG)
	@printf 'QEMU: %s\n' "$(QEMU) $(QEMUFLAGS) -kernel $<"
	@fifo="$(BUILD_DIR)/.qemu.fifo"; \
	pass="$(BUILD_DIR)/.qemu.pass"; \
	timedout="$(BUILD_DIR)/.qemu.timeout"; \
	rm -f "$$fifo" "$$pass" "$$timedout"; \
	mkfifo "$$fifo"; \
	$(QEMU) $(QEMUFLAGS) -kernel $< > "$$fifo" 2>&1 & \
	pid=$$!; \
	if [ "$(QEMU_TIMEOUT)" != "0" ]; then \
		(sleep "$(QEMU_TIMEOUT)"; \
		 if kill -0 $$pid 2>/dev/null && [ ! -f "$$pass" ]; then \
			touch "$$timedout"; \
			kill $$pid 2>/dev/null; \
		 fi) & \
		watchdog=$$!; \
	else \
		watchdog=""; \
	fi; \
	while IFS= read -r line; do \
		printf '%s\n' "$$line"; \
		case "$$line" in \
			*"$(PASS_SENTINEL)"*) touch "$$pass"; kill $$pid 2>/dev/null; break ;; \
		esac; \
	done < "$$fifo"; \
	wait $$pid; rc=$$?; \
	if [ -n "$$watchdog" ]; then kill $$watchdog 2>/dev/null; wait $$watchdog 2>/dev/null; fi; \
	rm -f "$$fifo"; \
	if [ -f "$$pass" ]; then \
		rm -f "$$pass" "$$timedout"; \
		printf '\033[32mQEMU: PASS\033[0m\n'; \
		exit 0; \
	fi; \
	if [ -f "$$timedout" ]; then \
		rm -f "$$timedout"; \
		printf 'QEMU: FAIL (timeout waiting for %s)\n' "$(PASS_SENTINEL)"; \
		exit 1; \
	fi; \
	printf 'QEMU: FAIL (exit %d before %s)\n' "$$rc" "$(PASS_SENTINEL)"; \
	exit $$rc

qemu-shell: qemu

nemu: $(BUILD_DIR)/$(TARGET).nemu.bin
	$(NEMU) $(NEMUFLAGS) $<

nemu-pass: $(BUILD_DIR)/$(TARGET).nemu.bin
	@printf 'NEMU: %s\n' "$(NEMU) $(NEMUFLAGS) $<"
	@fifo="$(BUILD_DIR)/.nemu.fifo"; \
	pass="$(BUILD_DIR)/.nemu.pass"; \
	timedout="$(BUILD_DIR)/.nemu.timeout"; \
	rm -f "$$fifo" "$$pass" "$$timedout"; \
	mkfifo "$$fifo"; \
	$(NEMU) $(NEMUFLAGS) $< > "$$fifo" 2>&1 & \
	pid=$$!; \
	if [ "$(NEMU_TIMEOUT)" != "0" ]; then \
		(sleep "$(NEMU_TIMEOUT)"; \
		 if kill -0 $$pid 2>/dev/null && [ ! -f "$$pass" ]; then \
			touch "$$timedout"; \
			kill $$pid 2>/dev/null; \
		 fi) & \
		watchdog=$$!; \
	else \
		watchdog=""; \
	fi; \
	while IFS= read -r line; do \
		printf '%s\n' "$$line"; \
		case "$$line" in \
			*"$(PASS_SENTINEL)"*) touch "$$pass"; kill $$pid 2>/dev/null; break ;; \
		esac; \
	done < "$$fifo"; \
	wait $$pid; rc=$$?; \
	if [ -n "$$watchdog" ]; then kill $$watchdog 2>/dev/null; wait $$watchdog 2>/dev/null; fi; \
	rm -f "$$fifo"; \
	if [ -f "$$pass" ]; then \
		rm -f "$$pass" "$$timedout"; \
		printf '\033[32mNEMU: PASS\033[0m\n'; \
		exit 0; \
	fi; \
	if [ -f "$$timedout" ]; then \
		rm -f "$$timedout"; \
		printf 'NEMU: FAIL (timeout waiting for %s)\n' "$(PASS_SENTINEL)"; \
		exit 1; \
	fi; \
	printf 'NEMU: FAIL (exit %d before %s)\n' "$$rc" "$(PASS_SENTINEL)"; \
	exit $$rc

XIANGSHAN_EMU ?= /nfs/home/yanyusong/xiangshan-build/16ae9ddc/emu-quad
XIANGSHANFLAGS ?= --no-diff --no-snapshot --ram-size $(MEM)MB
XIANGSHAN_TIMEOUT ?= 1800

xiangshan: $(BUILD_DIR)/$(TARGET).xiangshan.bin
	$(XIANGSHAN_EMU) $(XIANGSHANFLAGS) -i $<

xiangshan-pass: $(BUILD_DIR)/$(TARGET).xiangshan.bin
	@printf 'XIANGSHAN: %s\n' "$(XIANGSHAN_EMU) $(XIANGSHANFLAGS) -i $<"
	@fifo="$(BUILD_DIR)/.xiangshan.fifo"; \
	pass="$(BUILD_DIR)/.xiangshan.pass"; \
	timedout="$(BUILD_DIR)/.xiangshan.timeout"; \
	rm -f "$$fifo" "$$pass" "$$timedout"; \
	mkfifo "$$fifo"; \
	$(XIANGSHAN_EMU) $(XIANGSHANFLAGS) -i $< > "$$fifo" 2>&1 & \
	pid=$$!; \
	if [ "$(XIANGSHAN_TIMEOUT)" != "0" ]; then \
		(sleep "$(XIANGSHAN_TIMEOUT)"; \
		 if kill -0 $$pid 2>/dev/null && [ ! -f "$$pass" ]; then \
			touch "$$timedout"; \
			kill $$pid 2>/dev/null; \
		 fi) & \
		watchdog=$$!; \
	else \
		watchdog=""; \
	fi; \
	while IFS= read -r line; do \
		printf '%s\n' "$$line"; \
		case "$$line" in \
			*"$(PASS_SENTINEL)"*) touch "$$pass"; kill $$pid 2>/dev/null; break ;; \
		esac; \
	done < "$$fifo"; \
	wait $$pid; rc=$$?; \
	if [ -n "$$watchdog" ]; then kill $$watchdog 2>/dev/null; wait $$watchdog 2>/dev/null; fi; \
	rm -f "$$fifo"; \
	if [ -f "$$pass" ]; then \
		rm -f "$$pass" "$$timedout"; \
		printf '\033[32mXIANGSHAN: PASS\033[0m\n'; \
		exit 0; \
	fi; \
	if [ -f "$$timedout" ]; then \
		rm -f "$$timedout"; \
		printf 'XIANGSHAN: FAIL (timeout waiting for %s)\n' "$(PASS_SENTINEL)"; \
		exit 1; \
	fi; \
	printf 'XIANGSHAN: FAIL (exit %d before %s)\n' "$$rc" "$(PASS_SENTINEL)"; \
	exit $$rc

clean:
	rm -rf $(BUILD_DIR)

clean-all:
	rm -rf build/

-include $(SPIKE_OBJS:.o=.d) $(QEMU_OBJS:.o=.d) $(XIANGSHAN_OBJS:.o=.d) $(NEMU_OBJS:.o=.d) $(USER_OBJS:.o=.d) $(USER_COMMON:.o=.d) $(BUILD_DIR)/user/start.d
