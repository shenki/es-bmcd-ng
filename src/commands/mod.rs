pub mod board_info;
pub mod board_status;
pub mod keepalive;
pub mod led;
pub mod power;
pub mod power_info;
pub mod pvt_info;

use std::collections::HashMap;

use async_trait::async_trait;
use tracing::warn;

use crate::protocol::frame::Frame;
use crate::protocol::types::{CmdResult, CmdType};

#[async_trait]
pub trait CommandHandler: Send + Sync {
    async fn handle(&self, frame: &mut Frame) -> CmdResult;
}

pub struct Dispatcher {
    handlers: HashMap<CmdType, Box<dyn CommandHandler>>,
}

impl Dispatcher {
    pub fn new() -> Self {
        Self {
            handlers: HashMap::new(),
        }
    }

    pub fn register(&mut self, cmd: CmdType, handler: Box<dyn CommandHandler>) {
        self.handlers.insert(cmd, handler);
    }

    pub async fn dispatch(&self, frame: &mut Frame) -> CmdResult {
        match frame.cmd_type() {
            Ok(cmd) => {
                if let Some(handler) = self.handlers.get(&cmd) {
                    handler.handle(frame).await
                } else {
                    warn!(cmd = ?cmd, "no handler registered");
                    CmdResult::Error
                }
            }
            Err(raw) => {
                warn!(raw, "unknown command type");
                CmdResult::Error
            }
        }
    }
}
