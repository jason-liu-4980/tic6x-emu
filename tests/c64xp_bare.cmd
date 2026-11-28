/* Bare-metal TMS320C64x+ (C6455-class) linker command file for tic6x-emu. */

-heap  0x10000
-stack 0x10000

MEMORY
{
    L2  (RWX) : origin = 0x00800000, length = 0x00200000
    DDR (RW)  : origin = 0xE0000000, length = 0x01000000
}

SECTIONS
{
    .text       > L2
    .const      > L2
    .switch     > L2
    .cinit      > L2
    .pinit      > L2
    .init_array > L2

    GROUP
    {
        .neardata
        .rodata
        .bss
    } > DDR

    .data       > DDR
    .far        > DDR
    .fardata    > DDR
    .cio        > DDR
    .sysmem     > DDR
    .stack      > DDR
}
