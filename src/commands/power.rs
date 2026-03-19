use async_trait::async_trait;
use tracing::{error, info};

use crate::protocol::frame::Frame;
use crate::protocol::types::CmdResult;

use super::CommandHandler;

pub struct PowerOffHandler;

#[async_trait]
impl CommandHandler for PowerOffHandler {
    async fn handle(&self, _frame: &mut Frame) -> CmdResult {
        info!("power off requested by MCU");
        // Spawn detached so reply is sent before shutdown
        tokio::spawn(async {
            tokio::time::sleep(std::time::Duration::from_millis(100)).await;
            let status = tokio::process::Command::new("poweroff")
                .status()
                .await;
            if let Err(e) = status {
                error!(%e, "failed to execute poweroff");
            }
        });
        CmdResult::Success
    }
}

pub struct RebootWarmHandler;

#[async_trait]
impl CommandHandler for RebootWarmHandler {
    async fn handle(&self, _frame: &mut Frame) -> CmdResult {
        info!("warm reboot requested by MCU");
        tokio::spawn(async {
            tokio::time::sleep(std::time::Duration::from_millis(100)).await;
            // Set warm reboot mode
            if let Err(e) = tokio::fs::write("/sys/kernel/reboot/mode", "warm").await {
                error!(%e, "failed to set warm reboot mode");
            }
            let status = tokio::process::Command::new("reboot").status().await;
            if let Err(e) = status {
                error!(%e, "failed to execute reboot");
            }
        });
        CmdResult::Success
    }
}

pub struct RebootColdHandler;

#[async_trait]
impl CommandHandler for RebootColdHandler {
    async fn handle(&self, _frame: &mut Frame) -> CmdResult {
        info!("cold reboot requested by MCU");
        tokio::spawn(async {
            tokio::time::sleep(std::time::Duration::from_millis(100)).await;
            if let Err(e) = tokio::fs::write("/sys/kernel/reboot/mode", "cold").await {
                error!(%e, "failed to set cold reboot mode");
            }
            let status = tokio::process::Command::new("reboot").status().await;
            if let Err(e) = status {
                error!(%e, "failed to execute reboot");
            }
        });
        CmdResult::Success
    }
}
