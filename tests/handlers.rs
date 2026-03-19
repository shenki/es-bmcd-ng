use std::collections::HashMap;
use std::sync::Arc;

use async_trait::async_trait;

use es_bmcd_ng::commands::board_status::BoardStatusHandler;
use es_bmcd_ng::commands::keepalive::KeepaliveHandler;
use es_bmcd_ng::commands::led::LedHandler;
use es_bmcd_ng::commands::power_info::PowerInfoHandler;
use es_bmcd_ng::commands::pvt_info::PvtInfoHandler;
use es_bmcd_ng::commands::CommandHandler;
use es_bmcd_ng::commands::Dispatcher;
use es_bmcd_ng::hwmon::HwmonReader;
use es_bmcd_ng::protocol::frame::{
    Frame, CHECKSUM_OFFSET, FRAME_SIZE, HEADER_MAGIC, PAYLOAD_OFFSET, TAIL_MAGIC, TAIL_OFFSET,
};
use es_bmcd_ng::protocol::types::{CmdResult, CmdType, MsgType};

// -- Mock hwmon reader --

struct MockHwmonReader {
    values: HashMap<(String, String), u32>,
}

impl MockHwmonReader {
    fn new(entries: &[(&str, &str, u32)]) -> Self {
        let mut values = HashMap::new();
        for (label, file, val) in entries {
            values.insert((label.to_string(), file.to_string()), *val);
        }
        Self { values }
    }
}

#[async_trait]
impl HwmonReader for MockHwmonReader {
    async fn read_sensor(&self, label: &str, sensor_file: &str) -> u32 {
        self.values
            .get(&(label.to_string(), sensor_file.to_string()))
            .copied()
            .unwrap_or(0xFFFFFFFF)
    }
}

// -- Frame builder helper --

fn make_request(cmd: u8, data_len: u8) -> Frame {
    let mut buf = [0u8; FRAME_SIZE];
    buf[0..4].copy_from_slice(&HEADER_MAGIC);
    buf[8] = MsgType::Request as u8;
    buf[9] = cmd;
    buf[11] = data_len;
    buf[TAIL_OFFSET..TAIL_OFFSET + 4].copy_from_slice(&TAIL_MAGIC);
    let mut cksum = buf[8] ^ buf[9] ^ buf[11];
    for i in 0..data_len as usize {
        cksum ^= buf[PAYLOAD_OFFSET + i];
    }
    buf[CHECKSUM_OFFSET] = cksum;
    Frame::parse(buf).unwrap()
}

fn read_u32_le(frame: &Frame, payload_offset: usize) -> u32 {
    u32::from_le_bytes(
        frame.buf[PAYLOAD_OFFSET + payload_offset..PAYLOAD_OFFSET + payload_offset + 4]
            .try_into()
            .unwrap(),
    )
}

// -- Handler tests --

#[tokio::test]
async fn keepalive_returns_success() {
    let handler = KeepaliveHandler;
    let mut frame = make_request(0x00, 0);
    let result = handler.handle(&mut frame).await;
    assert_eq!(result, CmdResult::Success);
}

#[tokio::test]
async fn board_status_returns_success() {
    let handler = BoardStatusHandler;
    let mut frame = make_request(0x06, 0);
    let result = handler.handle(&mut frame).await;
    assert_eq!(result, CmdResult::Success);
}

#[tokio::test]
async fn led_returns_error() {
    let handler = LedHandler;
    let mut frame = make_request(0x04, 0);
    let result = handler.handle(&mut frame).await;
    assert_eq!(result, CmdResult::Error);
}

#[tokio::test]
async fn pvt_info_packs_three_u32_le() {
    let hwmon = Arc::new(MockHwmonReader::new(&[
        ("CPU Core Temperature", "temp1_input", 45000),
        ("npu_vdd", "temp1_input", 52000),
        ("FAN", "fan1_input", 3200),
    ]));
    let handler = PvtInfoHandler::new(hwmon);
    let mut frame = make_request(0x05, 12);
    let result = handler.handle(&mut frame).await;

    assert_eq!(result, CmdResult::Success);
    assert_eq!(read_u32_le(&frame, 0), 45000);
    assert_eq!(read_u32_le(&frame, 4), 52000);
    assert_eq!(read_u32_le(&frame, 8), 3200);
}

#[tokio::test]
async fn pvt_info_missing_sensors() {
    let hwmon = Arc::new(MockHwmonReader::new(&[]));
    let handler = PvtInfoHandler::new(hwmon);
    let mut frame = make_request(0x05, 12);
    let result = handler.handle(&mut frame).await;

    assert_eq!(result, CmdResult::Success);
    assert_eq!(read_u32_le(&frame, 0), 0xFFFFFFFF);
    assert_eq!(read_u32_le(&frame, 4), 0xFFFFFFFF);
    assert_eq!(read_u32_le(&frame, 8), 0xFFFFFFFF);
}

#[tokio::test]
async fn power_info_packs_three_u32_le() {
    let hwmon = Arc::new(MockHwmonReader::new(&[
        ("sys_power", "power1_input", 15000000),
        ("sys_power", "curr1_input", 1250),
        ("sys_power", "in1_input", 12000),
    ]));
    let handler = PowerInfoHandler::new(hwmon);
    let mut frame = make_request(0x07, 12);
    let result = handler.handle(&mut frame).await;

    assert_eq!(result, CmdResult::Success);
    assert_eq!(read_u32_le(&frame, 0), 15000000); // microwatts
    assert_eq!(read_u32_le(&frame, 4), 1250); // milliamps
    assert_eq!(read_u32_le(&frame, 8), 12000); // millivolts
}

#[tokio::test]
async fn power_info_missing_sensor() {
    let hwmon = Arc::new(MockHwmonReader::new(&[]));
    let handler = PowerInfoHandler::new(hwmon);
    let mut frame = make_request(0x07, 12);
    let result = handler.handle(&mut frame).await;

    assert_eq!(result, CmdResult::Success);
    assert_eq!(read_u32_le(&frame, 0), 0xFFFFFFFF);
    assert_eq!(read_u32_le(&frame, 4), 0xFFFFFFFF);
    assert_eq!(read_u32_le(&frame, 8), 0xFFFFFFFF);
}

// -- Dispatcher tests --

#[tokio::test]
async fn dispatcher_routes_to_correct_handler() {
    let hwmon: Arc<dyn HwmonReader> = Arc::new(MockHwmonReader::new(&[
        ("CPU Core Temperature", "temp1_input", 42000),
        ("npu_vdd", "temp1_input", 0),
        ("FAN", "fan1_input", 0),
    ]));

    let mut dispatcher = Dispatcher::new();
    dispatcher.register(CmdType::Keepalive, Box::new(KeepaliveHandler));
    dispatcher.register(CmdType::ControlLed, Box::new(LedHandler));
    dispatcher.register(CmdType::PvtInfo, Box::new(PvtInfoHandler::new(hwmon)));

    // Keepalive → success
    let mut frame = make_request(0x00, 0);
    assert_eq!(dispatcher.dispatch(&mut frame).await, CmdResult::Success);

    // LED → error
    let mut frame = make_request(0x04, 0);
    assert_eq!(dispatcher.dispatch(&mut frame).await, CmdResult::Error);

    // PvtInfo → success with data
    let mut frame = make_request(0x05, 12);
    assert_eq!(dispatcher.dispatch(&mut frame).await, CmdResult::Success);
    assert_eq!(read_u32_le(&frame, 0), 42000);
}

#[tokio::test]
async fn dispatcher_returns_error_for_unregistered_cmd() {
    let dispatcher = Dispatcher::new();
    let mut frame = make_request(0x06, 0);
    assert_eq!(dispatcher.dispatch(&mut frame).await, CmdResult::Error);
}

// -- Full reply pipeline test --

#[tokio::test]
async fn full_reply_pipeline() {
    let hwmon: Arc<dyn HwmonReader> = Arc::new(MockHwmonReader::new(&[
        ("sys_power", "power1_input", 10_000_000),
        ("sys_power", "curr1_input", 800),
        ("sys_power", "in1_input", 12500),
    ]));

    let handler = PowerInfoHandler::new(hwmon);

    // Build request with xTaskToNotify
    let mut buf = [0u8; FRAME_SIZE];
    buf[0..4].copy_from_slice(&HEADER_MAGIC);
    buf[4..8].copy_from_slice(&[0xCA, 0xFE, 0xBA, 0xBE]);
    buf[8] = MsgType::Request as u8;
    buf[9] = 0x07;
    buf[11] = 12;
    buf[TAIL_OFFSET..TAIL_OFFSET + 4].copy_from_slice(&TAIL_MAGIC);
    let mut cksum = buf[8] ^ buf[9] ^ buf[11];
    for i in 0..12 {
        cksum ^= buf[PAYLOAD_OFFSET + i];
    }
    buf[CHECKSUM_OFFSET] = cksum;

    let mut frame = Frame::parse(buf).unwrap();
    let result = handler.handle(&mut frame).await;
    frame.into_reply(result);

    // Verify the reply is a valid frame
    let reply = Frame::parse(frame.buf).unwrap();
    assert_eq!(reply.msg_type(), MsgType::Reply as u8);
    assert_eq!(reply.buf[10], CmdResult::Success as u8);
    assert_eq!(reply.cmd_type_raw(), 0x07);
    assert_eq!(reply.data_len(), 12);
    // xTaskToNotify preserved
    assert_eq!(&reply.buf[4..8], &[0xCA, 0xFE, 0xBA, 0xBE]);
    // Payload correct
    assert_eq!(read_u32_le(&reply, 0), 10_000_000);
    assert_eq!(read_u32_le(&reply, 4), 800);
    assert_eq!(read_u32_le(&reply, 8), 12500);
}
