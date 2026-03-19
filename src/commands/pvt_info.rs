use std::sync::Arc;

use async_trait::async_trait;

use crate::hwmon::HwmonReader;
use crate::protocol::frame::Frame;
use crate::protocol::types::CmdResult;

use super::CommandHandler;

pub struct PvtInfoHandler {
    hwmon: Arc<dyn HwmonReader>,
}

impl PvtInfoHandler {
    pub fn new(hwmon: Arc<dyn HwmonReader>) -> Self {
        Self { hwmon }
    }
}

#[async_trait]
impl CommandHandler for PvtInfoHandler {
    async fn handle(&self, frame: &mut Frame) -> CmdResult {
        let cpu_temp = self
            .hwmon
            .read_sensor("CPU Core Temperature", "temp1_input")
            .await;
        let npu_temp = self.hwmon.read_sensor("npu_vdd", "temp1_input").await;
        let fan_rpm = self.hwmon.read_sensor("FAN", "fan1_input").await;

        let payload = frame.payload_mut();
        payload[0..4].copy_from_slice(&cpu_temp.to_le_bytes());
        payload[4..8].copy_from_slice(&npu_temp.to_le_bytes());
        payload[8..12].copy_from_slice(&fan_rpm.to_le_bytes());

        CmdResult::Success
    }
}
