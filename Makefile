.PHONY: all clean flasher diag

all: flasher diag

flasher: flash_8bitdo_jl

flash_8bitdo_jl: tools/flash_8bitdo_jl.c
	clang -O2 -Wall -framework IOKit -framework CoreFoundation $< -o $@

diag: gamepad_diag

gamepad_diag: tools/gamepad_diag.swift
	swiftc -O $< -o $@

clean:
	rm -f flash_8bitdo_jl gamepad_diag
