// Warren: a libc-free aarch64 hello world for the stage-1 as and ld: the write
// and exit system calls (64 and 93), no C library, no startup files.
	.text
	.globl	_start
_start:
	mov	x0, #1			// stdout
	adr	x1, msg
	mov	x2, #msglen
	mov	x8, #64			// write
	svc	#0
	mov	x0, #0
	mov	x8, #93			// exit
	svc	#0
	.section .rodata
msg:
	.ascii	"hello from stage-1 as and ld\n"
	.set	msglen, . - msg
	.section .note.GNU-stack,"",%progbits
