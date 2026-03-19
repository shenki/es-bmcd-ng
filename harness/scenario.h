/*
 * scenario.h — Helpers for building test scenarios
 */
#ifndef SCENARIO_H
#define SCENARIO_H

#include "es_bmcd_shim.h"
#include <string.h>

/* Compute XOR checksum matching es-bmcd protocol */
static inline uint8_t frame_checksum(const uint8_t *buf)
{
    uint8_t cksum = buf[OFF_MSG_TYPE] ^ buf[OFF_CMD_TYPE] ^ buf[OFF_DATA_LEN];
    int data_len = buf[OFF_DATA_LEN];
    if (data_len > PAYLOAD_MAX)
        data_len = PAYLOAD_MAX;
    for (int i = 0; i < data_len; i++)
        cksum ^= buf[PAYLOAD_OFFSET + i];
    return cksum;
}

/* Build a request frame in-place */
static inline void build_request(uint8_t *frame, uint8_t cmd, const uint8_t *payload, uint8_t payload_len)
{
    memset(frame, 0, FRAME_SIZE);
    /* Header magic */
    frame[0] = HEADER_MAGIC_0;
    frame[1] = HEADER_MAGIC_1;
    frame[2] = HEADER_MAGIC_2;
    frame[3] = HEADER_MAGIC_3;
    /* Message type = request */
    frame[OFF_MSG_TYPE] = MSG_REQUEST;
    /* Command type */
    frame[OFF_CMD_TYPE] = cmd;
    /* Data length */
    frame[OFF_DATA_LEN] = payload_len;
    /* Payload */
    if (payload && payload_len > 0)
        memcpy(&frame[PAYLOAD_OFFSET], payload, payload_len);
    /* Tail magic */
    frame[TAIL_OFFSET + 0] = TAIL_MAGIC_0;
    frame[TAIL_OFFSET + 1] = TAIL_MAGIC_1;
    frame[TAIL_OFFSET + 2] = TAIL_MAGIC_2;
    frame[TAIL_OFFSET + 3] = TAIL_MAGIC_3;
    /* Checksum */
    frame[CHECKSUM_OFFSET] = frame_checksum(frame);
}

/* Default board info: "HiFive Premier P550" + padding */
static inline void default_board_info(uint8_t *info)
{
    memset(info, 0, 33);
    const char *s = "HiFive Premier P550\x00Rev1.0\x00SN0001";
    memcpy(info, s, 32);
}

/* Add a hwmon entry with a label and one sensor file */
static inline void add_hwmon_sensor(struct scenario *sc, const char *dirname,
                                    const char *label, const char *sensor_name,
                                    const char *sensor_value)
{
    if (sc->num_hwmon_entries >= MAX_HWMON_ENTRIES)
        return;
    struct hwmon_entry *e = &sc->hwmon[sc->num_hwmon_entries];
    memset(e, 0, sizeof(*e));
    strncpy(e->dirname, dirname, HWMON_NAME_MAX - 1);
    strncpy(e->label, label, HWMON_NAME_MAX - 1);
    strncpy(e->files[0].name, sensor_name, HWMON_NAME_MAX - 1);
    strncpy(e->files[0].value, sensor_value, SYSFS_CONTENT_MAX - 1);
    e->num_files = 1;
    sc->num_hwmon_entries++;
}

/* Add a hwmon entry with multiple sensor files */
static inline void add_hwmon_multi(struct scenario *sc, const char *dirname,
                                   const char *label, int nfiles,
                                   const char *names[], const char *values[])
{
    if (sc->num_hwmon_entries >= MAX_HWMON_ENTRIES)
        return;
    struct hwmon_entry *e = &sc->hwmon[sc->num_hwmon_entries];
    memset(e, 0, sizeof(*e));
    strncpy(e->dirname, dirname, HWMON_NAME_MAX - 1);
    strncpy(e->label, label, HWMON_NAME_MAX - 1);
    for (int i = 0; i < nfiles && i < MAX_HWMON_FILES; i++) {
        strncpy(e->files[i].name, names[i], HWMON_NAME_MAX - 1);
        strncpy(e->files[i].value, values[i], SYSFS_CONTENT_MAX - 1);
    }
    e->num_files = nfiles < MAX_HWMON_FILES ? nfiles : MAX_HWMON_FILES;
    sc->num_hwmon_entries++;
}

#endif /* SCENARIO_H */
