/* Bare-metal TMS320C66x linker command file for tic6x-emu test suite */

-heap  0x10000
-stack 0x10000

MEMORY
{
    DSS_L2 (RWX) : origin = 0x00800000, length = 0x00100000
    DSS_L3 (RW)  : origin = 0x88000000, length = 0x00400000
}

SECTIONS
{
    .text       > DSS_L2
    .const      > DSS_L2
    .switch     > DSS_L2
    .cinit      > DSS_L2
    .pinit      > DSS_L2
    .init_array > DSS_L2

    GROUP
    {
        .neardata
        .rodata
        .bss
    } > DSS_L3

    .data       > DSS_L3
    .far        > DSS_L3
    .fardata    > DSS_L3
    .cio        > DSS_L3
    .sysmem     > DSS_L3
    .stack      > DSS_L3
}
