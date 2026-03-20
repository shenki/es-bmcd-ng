use std::os::unix::io::{AsRawFd, FromRawFd, OwnedFd};

use async_trait::async_trait;
use tokio::io::unix::AsyncFd;
use tracing::debug;

use crate::error::TransportError;
use crate::protocol::frame::FRAME_SIZE;

use super::Transport;

/// Raw fd-based transport for PTYs (e.g. socat-bridged UART on macOS).
///
/// Unlike UartTransport, this does not attempt serial port configuration
/// (baud rate, parity, etc.), making it compatible with PTY devices.
/// Uses AsyncFd for kqueue/epoll-backed async I/O on character devices.
pub struct PtyTransport {
    fd: AsyncFd<OwnedFd>,
}

impl PtyTransport {
    pub fn open(path: &str) -> Result<Self, TransportError> {
        use std::fs::OpenOptions;

        let file = OpenOptions::new()
            .read(true)
            .write(true)
            .open(path)?;

        let raw_fd = file.as_raw_fd();

        // Set non-blocking
        unsafe {
            let flags = libc::fcntl(raw_fd, libc::F_GETFL);
            libc::fcntl(raw_fd, libc::F_SETFL, flags | libc::O_NONBLOCK);
        }

        // Consume the File into an OwnedFd so it doesn't close on drop
        let owned: OwnedFd = unsafe { OwnedFd::from_raw_fd(raw_fd) };
        std::mem::forget(file);

        let async_fd = AsyncFd::new(owned)
            .map_err(|e| TransportError::Io(e))?;

        debug!(path, "PTY transport opened");
        Ok(Self { fd: async_fd })
    }
}

#[async_trait]
impl Transport for PtyTransport {
    async fn recv(&mut self) -> Result<Option<Vec<u8>>, TransportError> {
        let mut buf = vec![0u8; FRAME_SIZE];
        let mut pos = 0;

        while pos < FRAME_SIZE {
            let mut guard = self.fd.readable().await
                .map_err(|e| TransportError::Io(e))?;

            match guard.try_io(|inner| {
                let fd = inner.as_raw_fd();
                let ptr = buf[pos..].as_mut_ptr() as *mut libc::c_void;
                let len = FRAME_SIZE - pos;
                let n = unsafe { libc::read(fd, ptr, len) };
                if n < 0 {
                    Err(std::io::Error::last_os_error())
                } else {
                    Ok(n as usize)
                }
            }) {
                Ok(Ok(0)) => return Ok(None),
                Ok(Ok(n)) => {
                    pos += n;
                    if pos < FRAME_SIZE {
                        debug!(pos, "partial read, waiting for remaining bytes");
                    }
                }
                Ok(Err(e)) if e.kind() == std::io::ErrorKind::WouldBlock => {
                    continue;
                }
                Ok(Err(e)) => return Err(TransportError::Io(e)),
                Err(_would_block) => continue,
            }
        }

        Ok(Some(buf))
    }

    async fn send(&mut self, data: &[u8]) -> Result<(), TransportError> {
        let mut written = 0;
        while written < data.len() {
            let mut guard = self.fd.writable().await
                .map_err(|e| TransportError::Io(e))?;

            match guard.try_io(|inner| {
                let fd = inner.as_raw_fd();
                let ptr = data[written..].as_ptr() as *const libc::c_void;
                let len = data.len() - written;
                let n = unsafe { libc::write(fd, ptr, len) };
                if n < 0 {
                    Err(std::io::Error::last_os_error())
                } else {
                    Ok(n as usize)
                }
            }) {
                Ok(Ok(n)) => written += n,
                Ok(Err(e)) if e.kind() == std::io::ErrorKind::WouldBlock => continue,
                Ok(Err(e)) => return Err(TransportError::Io(e)),
                Err(_would_block) => continue,
            }
        }
        Ok(())
    }

    async fn shutdown(&mut self) -> Result<(), TransportError> {
        debug!("PTY transport shutting down");
        Ok(())
    }
}
