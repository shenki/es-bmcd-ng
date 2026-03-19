use thiserror::Error;

#[derive(Debug, Error)]
pub enum TransportError {
    #[error("I/O error: {0}")]
    Io(#[from] std::io::Error),

    #[error("serial port error: {0}")]
    Serial(#[from] tokio_serial::Error),

    #[error("incomplete read: got {got} bytes, expected {expected}")]
    IncompleteRead { got: usize, expected: usize },

    #[error("transport shut down")]
    Shutdown,
}
