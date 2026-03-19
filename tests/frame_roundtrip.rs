use es_bmcd_ng::protocol::frame::{
    Frame, CHECKSUM_OFFSET, FRAME_SIZE, HEADER_MAGIC, PAYLOAD_OFFSET, TAIL_MAGIC, TAIL_OFFSET,
};
use es_bmcd_ng::protocol::types::{CmdResult, CmdType, MsgType};

fn make_request(cmd: u8, payload: &[u8]) -> [u8; FRAME_SIZE] {
    let mut buf = [0u8; FRAME_SIZE];
    buf[0..4].copy_from_slice(&HEADER_MAGIC);
    buf[8] = MsgType::Request as u8;
    buf[9] = cmd;
    buf[11] = payload.len() as u8;
    buf[PAYLOAD_OFFSET..PAYLOAD_OFFSET + payload.len()].copy_from_slice(payload);
    buf[TAIL_OFFSET..TAIL_OFFSET + 4].copy_from_slice(&TAIL_MAGIC);
    // Compute checksum
    let mut cksum = buf[8] ^ buf[9] ^ buf[11];
    for i in 0..payload.len() {
        cksum ^= buf[PAYLOAD_OFFSET + i];
    }
    buf[CHECKSUM_OFFSET] = cksum;
    buf
}

#[test]
fn all_cmd_types_parse() {
    for cmd in 0x00..=0x08u8 {
        let buf = make_request(cmd, &[]);
        let frame = Frame::parse(buf).unwrap();
        assert_eq!(frame.cmd_type(), CmdType::try_from(cmd));
    }
}

#[test]
fn reply_preserves_task_id() {
    let mut buf = make_request(0x05, &[0; 12]);
    // Set a fake xTaskToNotify
    buf[4..8].copy_from_slice(&[0xDE, 0xAD, 0xBE, 0xEF]);
    // Recompute checksum (xTaskToNotify is not part of checksum)
    let mut cksum = buf[8] ^ buf[9] ^ buf[11];
    for i in 0..12 {
        cksum ^= buf[PAYLOAD_OFFSET + i];
    }
    buf[CHECKSUM_OFFSET] = cksum;

    let mut frame = Frame::parse(buf).unwrap();
    frame.into_reply(CmdResult::Success);

    // xTaskToNotify preserved
    assert_eq!(&frame.buf[4..8], &[0xDE, 0xAD, 0xBE, 0xEF]);
    // msg_type changed to REPLY
    assert_eq!(frame.msg_type(), MsgType::Reply as u8);
    // Parses clean
    Frame::parse(frame.buf).unwrap();
}

#[test]
fn error_reply_from_garbage() {
    let garbage = [0xFFu8; FRAME_SIZE];
    assert!(Frame::parse(garbage).is_err());

    let reply = Frame::make_error_reply(garbage);
    assert_eq!(reply.msg_type(), MsgType::Reply as u8);
    assert_eq!(reply.buf[10], CmdResult::Error as u8);
}

#[test]
fn max_payload() {
    let payload = [0xAB; 250];
    let buf = make_request(0x05, &payload);
    let frame = Frame::parse(buf).unwrap();
    assert_eq!(frame.data_len(), 250);
    assert_eq!(frame.payload(), &payload[..]);
}
