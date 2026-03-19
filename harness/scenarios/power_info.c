/*
 * Scenario: power sensor query (cmd 0x07)
 * Expects reply with power (LE u32), current (LE u32), voltage (LE u32)
 * at payload offsets 0, 4, 8.
 */
#include "../scenario.h"

static struct scenario sc;

const struct scenario *scenario_power_info_build(void)
{
    memset(&sc, 0, sizeof(sc));
    sc.name = "power_info";
    sc.num_input_frames = 1;
    build_request(sc.input_frames[0], CMD_POWER_INFO, NULL, 0);
    default_board_info(sc.board_info);

    /* sys_power hwmon: power=25000000 uW, current=2083333 uA, voltage=12000 mV */
    const char *names[] = { "power1_input", "curr1_input", "in1_input" };
    const char *values[] = { "25000000\n", "2083333\n", "12000\n" };
    add_hwmon_multi(&sc, "hwmon3", "sys_power", 3, names, values);

    return &sc;
}
