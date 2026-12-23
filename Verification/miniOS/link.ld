OUTPUT_ARCH(riscv)
ENTRY(_entry)

BASE_ADDRESS = 0x80000000;

SECTIONS
{
  . = BASE_ADDRESS;

  .text : {
    *(.text.entry)
    *(.text .text.*)
    . = ALIGN(0x1000);
    PROVIDE(etext = .);
  }

  .rodata : {
    *(.srodata .srodata.*)
    *(.rodata .rodata.*)
  }

  .data : {
    *(.sdata .sdata.*)
    *(.data .data.*)
  }

  . = ALIGN(64);
  .tohost : {
    *(.tohost)
  }

  . = ALIGN(0x1000);
  .trampoline : {
    *(.trampsec)
  }

  . = ALIGN(0x1000);
  .bss : {
    PROVIDE(bss_start = .);
    *(.sbss .sbss.*)
    *(.bss .bss.*)
    *(COMMON)
    . = ALIGN(0x1000);
    PROVIDE(bss_end = .);
  }

  . = ALIGN(0x1000);
  PROVIDE(end = .);
}
