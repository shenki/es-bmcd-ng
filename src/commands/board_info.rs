use async_trait::async_trait;
use tokio::io::{AsyncReadExt, AsyncSeekExt};
use tracing::error;

use crate::protocol::frame::Frame;
use crate::protocol::types::CmdResult;

use super::CommandHandler;

const MTD_DEVICE: &str = "/dev/mtd0";
const BOARD_INFO_OFFSET: u64 = 0xF80000;
const BOARD_INFO_LEN: usize = 33;

pub struct BoardInfoHandler;

#[async_trait]
impl CommandHandler for BoardInfoHandler {
    async fn handle(&self, frame: &mut Frame) -> CmdResult {
        match read_board_info().await {
            Ok(data) => {
                frame.payload_mut()[..BOARD_INFO_LEN].copy_from_slice(&data);
                CmdResult::Success
            }
            Err(e) => {
                error!(%e, "failed to read board info from {}", MTD_DEVICE);
                CmdResult::Error
            }
        }
    }
}

async fn read_board_info() -> std::io::Result<[u8; BOARD_INFO_LEN]> {
    let mut file = tokio::fs::File::open(MTD_DEVICE).await?;
    file.seek(std::io::SeekFrom::Start(BOARD_INFO_OFFSET))
        .await?;
    let mut buf = [0u8; BOARD_INFO_LEN];
    file.read_exact(&mut buf).await?;
    Ok(buf)
}
