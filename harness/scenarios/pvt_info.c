/*
 * Scenario: PVT sensor query (cmd 0x05)
 * Expects reply with cpu_temp (LE u32), npu_temp (LE u32), fan_rpm (LE u32)
 * at payload offsets 0, 4, 8.
 */
#include "../scenario.h"

static struct scenario sc;

const struct scenario *scenario_pvt_info_build(void)
{
    memset(&sc, 0, sizeof(sc));
    sc.name = "pvt_info";
    sc.num_input_frames = 1;
    build_request(sc.input_frames[0], CMD_PVT_INFO, NULL, 0);
    default_board_info(sc.board_info);

    /* CPU temp: 45000 milli-degrees */
    add_hwmon_sensor(&sc, "hwmon0", "CPU Core Temperature", "temp1_input", "45000\n");
    /* NPU temp: 52000 */
    add_hwmon_sensor(&sc, "hwmon1", "npu_vdd", "temp1_input", "52000\n");
    /* Fan: 3200 RPM */
    add_hwmon_sensor(&sc, "hwmon2", "FAN", "fan1_input", "3200\n");

    return &sc;
}
