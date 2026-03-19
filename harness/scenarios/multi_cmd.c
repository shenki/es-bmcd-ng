/*
 * Scenario: interleaved commands
 * Sends keepalive, board_info, pvt_info, power_info, board_status in sequence.
 * Tests that the daemon handles multiple commands without confusion.
 */
#include "../scenario.h"

static struct scenario sc;

const struct scenario *scenario_multi_cmd_build(void)
{
    memset(&sc, 0, sizeof(sc));
    sc.name = "multi_cmd";
    sc.num_input_frames = 5;

    build_request(sc.input_frames[0], CMD_KEEPALIVE, NULL, 0);
    build_request(sc.input_frames[1], CMD_BOARD_INFO, NULL, 0);
    build_request(sc.input_frames[2], CMD_PVT_INFO, NULL, 0);
    build_request(sc.input_frames[3], CMD_POWER_INFO, NULL, 0);
    build_request(sc.input_frames[4], CMD_BOARD_STATUS, NULL, 0);

    default_board_info(sc.board_info);

    add_hwmon_sensor(&sc, "hwmon0", "CPU Core Temperature", "temp1_input", "45000\n");
    add_hwmon_sensor(&sc, "hwmon1", "npu_vdd", "temp1_input", "52000\n");
    add_hwmon_sensor(&sc, "hwmon2", "FAN", "fan1_input", "3200\n");

    const char *names[] = { "power1_input", "curr1_input", "in1_input" };
    const char *values[] = { "25000000\n", "2083333\n", "12000\n" };
    add_hwmon_multi(&sc, "hwmon3", "sys_power", 3, names, values);

    return &sc;
}
