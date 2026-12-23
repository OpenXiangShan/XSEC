ENTRY(_start)

SECTIONS
{
  . = 0;

  .text : {
    KEEP(*(.text.start))
    *(.text .text.*)
  }

  .rodata : ALIGN(8) {
    *(.srodata .srodata.*)
    *(.rodata .rodata.*)
  }

  .data : ALIGN(8) {
    PROVIDE(__global_pointer$ = . + 0x800);
    *(.sdata .sdata.*)
    *(.data .data.*)
    . = ALIGN(8);
    __bss_start = .;
    *(.sbss .sbss.*)
    *(.bss .bss.*)
    *(COMMON)
    . = ALIGN(8);
    __BSS_END__ = .;
  }

  _edata = .;
  _end = .;

  /DISCARD/ : {
    *(.eh_frame .eh_frame.*)
    *(.eh_frame_hdr)
    *(.comment)
    *(.riscv.attributes)
  }
}
