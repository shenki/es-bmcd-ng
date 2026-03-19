use async_trait::async_trait;
use tracing::debug;

use crate::protocol::frame::Frame;
use crate::protocol::types::CmdResult;

use super::CommandHandler;

pub struct LedHandler;

#[async_trait]
impl CommandHandler for LedHandler {
    async fn handle(&self, _frame: &mut Frame) -> CmdResult {
        debug!("LED control not implemented");
        CmdResult::Error
    }
}
