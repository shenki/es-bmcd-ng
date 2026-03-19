use std::sync::Arc;

use async_trait::async_trait;

use crate::hwmon::HwmonReader;
use crate::protocol::frame::Frame;
use crate::protocol::types::CmdResult;

use super::CommandHandler;

pub struct PowerInfoHandler {
    hwmon: Arc<dyn HwmonReader>,
}

impl PowerInfoHandler {
    pub fn new(hwmon: Arc<dyn HwmonReader>) -> Self {
        Self { hwmon }
    }
}

#[async_trait]
impl CommandHandler for PowerInfoHandler {
    async fn handle(&self, frame: &mut Frame) -> CmdResult {
        let power = self.hwmon.read_sensor("sys_power", "power1_input").await;
        let current = self.hwmon.read_sensor("sys_power", "curr1_input").await;
        let voltage = self.hwmon.read_sensor("sys_power", "in1_input").await;

        let payload = frame.payload_mut();
        payload[0..4].copy_from_slice(&power.to_le_bytes());
        payload[4..8].copy_from_slice(&current.to_le_bytes());
        payload[8..12].copy_from_slice(&voltage.to_le_bytes());

        CmdResult::Success
    }
}
