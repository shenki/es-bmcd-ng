# Makefile for es-bmcd LD_PRELOAD test harness
#
# Usage:
#   make                          # native build (for local smoke testing)
#   make CROSS=riscv64-linux-gnu- # cross-compile for riscv64
#   make clean

CROSS ?=
CC = $(CROSS)gcc
CFLAGS = -Wall -Wextra -Wno-unused-parameter -fPIC -O2 -D_GNU_SOURCE
LDFLAGS = -shared -ldl

TARGET = es_bmcd_shim.so

SRCS = es_bmcd_shim.c \
       scenarios/keepalive.c \
       scenarios/board_info.c \
       scenarios/pvt_info.c \
       scenarios/power_info.c \
       scenarios/multi_cmd.c \
       scenarios/corrupt_frame.c

OBJS = $(SRCS:.c=.o)

all: $(TARGET)

$(TARGET): $(OBJS)
	$(CC) $(CFLAGS) $(LDFLAGS) -o $@ $^

%.o: %.c es_bmcd_shim.h scenario.h
	$(CC) $(CFLAGS) -c -o $@ $<

clean:
	rm -f $(TARGET) $(OBJS)

.PHONY: all clean
