/*
 * Scenario: read board info (cmd 0x03)
 * Expects reply with 33 bytes of board info from MTD at offset 0xF80000.
 */
#include "../scenario.h"

static struct scenario sc;

const struct scenario *scenario_board_info_build(void)
{
    memset(&sc, 0, sizeof(sc));
    sc.name = "board_info";
    sc.num_input_frames = 1;
    build_request(sc.input_frames[0], CMD_BOARD_INFO, NULL, 0);
    default_board_info(sc.board_info);
    return &sc;
}
