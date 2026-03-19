/*
 * es_bmcd_shim.h — LD_PRELOAD shim for es-bmcd equivalence testing
 *
 * Intercepts libc calls to mock /dev/ttyS2, /dev/mtd0, /sys/class/hwmon, etc.
 * Works with both the original RISC-V es-bmcd binary (under qemu-user) and
 * the Rust es-bmcd-ng reimplementation.
 */
#ifndef ES_BMCD_SHIM_H
#define ES_BMCD_SHIM_H

#include <stdint.h>
#include <stddef.h>
#include <sys/types.h>

/* Protocol constants (must match es-bmcd-ng/src/protocol/frame.rs) */
#define FRAME_SIZE       267
#define HEADER_MAGIC_0   0x55
#define HEADER_MAGIC_1   0xAA
#define HEADER_MAGIC_2   0x5A
#define HEADER_MAGIC_3   0xA5
#define TAIL_MAGIC_0     0xBA
#define TAIL_MAGIC_1     0xBD
#define TAIL_MAGIC_2     0xBA
#define TAIL_MAGIC_3     0xBD
#define PAYLOAD_OFFSET   12
#define PAYLOAD_MAX      250
#define CHECKSUM_OFFSET  262
#define TAIL_OFFSET      263

/* Frame field offsets */
#define OFF_MSG_TYPE     8
#define OFF_CMD_TYPE     9
#define OFF_CMD_RESULT   10
#define OFF_DATA_LEN     11

/* Message types */
#define MSG_REQUEST      0x01
#define MSG_REPLY        0x02
#define MSG_NOTIFY       0x03

/* Command types */
#define CMD_KEEPALIVE    0x00
#define CMD_POWEROFF     0x01
#define CMD_REBOOT_WARM  0x02
#define CMD_BOARD_INFO   0x03
#define CMD_LED          0x04
#define CMD_PVT_INFO     0x05
#define CMD_BOARD_STATUS 0x06
#define CMD_POWER_INFO   0x07
#define CMD_REBOOT_COLD  0x08

/* Command results */
#define RESULT_SUCCESS   0x00
#define RESULT_ERROR     0x01

/* Shim limits */
#define MAX_FRAMES       32
#define MAX_VDEVS        64
#define MAX_HWMON_ENTRIES 16
#define MAX_HWMON_FILES  8
#define SYSFS_CONTENT_MAX 128
#define HWMON_NAME_MAX   64
#define HWMON_PATH_MAX   256

/* Fake fd range: 100..100+MAX_VDEVS */
#define FAKE_FD_BASE     100

/* Environment variables */
#define ENV_SCENARIO     "ES_BMCD_SHIM_SCENARIO"
#define ENV_OUTPUT       "ES_BMCD_SHIM_OUTPUT"
#define ENV_LOG          "ES_BMCD_SHIM_LOG"

/* Virtual device types */
enum vdev_type {
    VDEV_NONE = 0,
    VDEV_UART,
    VDEV_MTD,
    VDEV_SYSFS_FILE,
    VDEV_SYSFS_DIR,
};

/* UART virtual device state */
struct uart_state {
    /* Input frames to feed to the daemon */
    uint8_t frames_in[MAX_FRAMES][FRAME_SIZE];
    int num_frames_in;
    int next_frame;
    int byte_pos;

    /* Captured output (reply) frames */
    uint8_t frames_out[MAX_FRAMES][FRAME_SIZE];
    int num_frames_out;
    int write_pos;
};

/* MTD virtual device state */
struct mtd_state {
    uint8_t board_info[33];
    off_t pos;
};

/* sysfs file virtual device */
struct sysfs_file_state {
    char content[SYSFS_CONTENT_MAX];
    size_t len;
    size_t pos;
};

/* hwmon directory entry for synthetic /sys/class/hwmon */
struct hwmon_file {
    char name[HWMON_NAME_MAX];
    char value[SYSFS_CONTENT_MAX];
};

struct hwmon_entry {
    char dirname[HWMON_NAME_MAX];    /* "hwmon0", "hwmon1", etc. */
    char label[HWMON_NAME_MAX];      /* content of label file */
    struct hwmon_file files[MAX_HWMON_FILES];
    int num_files;
};

/* sysfs directory virtual device (for opendir/readdir) */
struct sysfs_dir_state {
    int entry_idx;  /* index into global hwmon_entries[] */
};

/* Virtual device */
struct vdev {
    enum vdev_type type;
    int in_use;
    union {
        struct uart_state uart;
        struct mtd_state mtd;
        struct sysfs_file_state sysfs;
        struct sysfs_dir_state dir;
    };
};

/* Scenario descriptor (compiled-in C scenarios) */
struct scenario {
    const char *name;
    int num_input_frames;
    uint8_t input_frames[MAX_FRAMES][FRAME_SIZE];
    uint8_t board_info[33];
    int num_hwmon_entries;
    struct hwmon_entry hwmon[MAX_HWMON_ENTRIES];
};

/* Scenario registry — defined in scenario files, collected by the linker */
struct scenario_entry {
    const char *name;
    const struct scenario *(*build)(void);
};

#endif /* ES_BMCD_SHIM_H */
