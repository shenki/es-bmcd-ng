pub mod pty;
pub mod uart;

use crate::error::TransportError;
use async_trait::async_trait;

/// Message-level transport abstraction.
///
/// Implementations handle framing internally — the caller sends and receives
/// complete application-layer messages (267-byte frames for UART, or future
/// MCTP packets). Command dispatch never sees transport details.
#[async_trait]
pub trait Transport: Send + Sync {
    /// Receive one complete message. Returns None on clean shutdown.
    async fn recv(&mut self) -> Result<Option<Vec<u8>>, TransportError>;

    /// Send one complete message.
    async fn send(&mut self, data: &[u8]) -> Result<(), TransportError>;

    /// Gracefully shut down the transport.
    async fn shutdown(&mut self) -> Result<(), TransportError>;
}
