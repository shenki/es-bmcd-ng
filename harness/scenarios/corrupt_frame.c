/*
 * Scenario: corrupt frame — bad checksum
 * Sends a frame with an intentionally wrong checksum.
 * Expects an error reply (cmd_result = 0x01).
 */
#include "../scenario.h"

static struct scenario sc;

const struct scenario *scenario_corrupt_frame_build(void)
{
    memset(&sc, 0, sizeof(sc));
    sc.name = "corrupt_frame";
    sc.num_input_frames = 1;

    /* Build a valid board_info request, then corrupt the checksum */
    build_request(sc.input_frames[0], CMD_BOARD_INFO, NULL, 0);
    sc.input_frames[0][CHECKSUM_OFFSET] ^= 0xFF;

    default_board_info(sc.board_info);
    return &sc;
}
