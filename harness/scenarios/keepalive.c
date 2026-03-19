/*
 * Scenario: keepalive exchange
 * Send a single keepalive (cmd 0x00) request, expect a reply.
 *
 * Known divergence:
 *   Original es-bmcd: returns error (cmd falls through to default)
 *   es-bmcd-ng:       returns success
 */
#include "../scenario.h"

static struct scenario sc;

const struct scenario *scenario_keepalive_build(void)
{
    memset(&sc, 0, sizeof(sc));
    sc.name = "keepalive";
    sc.num_input_frames = 1;
    build_request(sc.input_frames[0], CMD_KEEPALIVE, NULL, 0);
    default_board_info(sc.board_info);
    return &sc;
}
