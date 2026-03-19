use async_trait::async_trait;
use tokio::io::{AsyncReadExt, AsyncWriteExt};
use tokio_serial::SerialPortBuilderExt;
use tracing::{debug, warn};

use crate::error::TransportError;
use crate::protocol::frame::FRAME_SIZE;

use super::Transport;

pub struct UartTransport {
    port: tokio_serial::SerialStream,
}

impl UartTransport {
    pub fn open(device: &str, baud_rate: u32) -> Result<Self, TransportError> {
        let port = tokio_serial::new(device, baud_rate)
            .data_bits(tokio_serial::DataBits::Eight)
            .parity(tokio_serial::Parity::None)
            .stop_bits(tokio_serial::StopBits::One)
            .flow_control(tokio_serial::FlowControl::None)
            .open_native_async()?;

        debug!(device, baud_rate, "UART transport opened");
        Ok(Self { port })
    }
}

#[async_trait]
impl Transport for UartTransport {
    async fn recv(&mut self) -> Result<Option<Vec<u8>>, TransportError> {
        let mut buf = vec![0u8; FRAME_SIZE];
        let mut pos = 0;

        // Read until we have a full frame
        while pos < FRAME_SIZE {
            match self.port.read(&mut buf[pos..]).await {
                Ok(0) => return Ok(None), // EOF
                Ok(n) => {
                    pos += n;
                    if pos < FRAME_SIZE {
                        debug!(pos, "partial read, waiting for remaining bytes");
                    }
                }
                Err(e) if e.kind() == std::io::ErrorKind::TimedOut => {
                    if pos > 0 {
                        warn!(pos, "timeout during partial frame read, discarding");
                        pos = 0;
                    }
                    continue;
                }
                Err(e) => return Err(TransportError::Io(e)),
            }
        }

        Ok(Some(buf))
    }

    async fn send(&mut self, data: &[u8]) -> Result<(), TransportError> {
        self.port.write_all(data).await?;
        self.port.flush().await?;
        Ok(())
    }

    async fn shutdown(&mut self) -> Result<(), TransportError> {
        debug!("UART transport shutting down");
        Ok(())
    }
}
