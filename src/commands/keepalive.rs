use async_trait::async_trait;

use crate::protocol::frame::Frame;
use crate::protocol::types::CmdResult;

use super::CommandHandler;

pub struct KeepaliveHandler;

#[async_trait]
impl CommandHandler for KeepaliveHandler {
    async fn handle(&self, _frame: &mut Frame) -> CmdResult {
        CmdResult::Success
    }
}
