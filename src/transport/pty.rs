use std::os::unix::fs::FileTypeExt;
use std::os::unix::io::{AsRawFd, FromRawFd, OwnedFd};

use async_trait::async_trait;
use tokio::io::{AsyncReadExt, AsyncWriteExt};
use tokio::net::UnixStream;
use tracing::debug;

use crate::error::TransportError;
use crate::protocol::frame::FRAME_SIZE;

use super::Transport;

/// Raw transport for PTYs and unix sockets.
///
/// Unlike UartTransport, this does not attempt serial port configuration
/// (baud rate, parity, etc.), making it compatible with PTY devices and
/// unix domain sockets.
pub enum PtyTransport {
    Socket(UnixStream),
    Fd(tokio::io::unix::AsyncFd<OwnedFd>),
}

impl PtyTransport {
    pub async fn open(path: &str) -> Result<Self, TransportError> {
        if std::fs::metadata(path)
            .map(|m| m.file_type().is_socket())
            .unwrap_or(false)
        {
            let stream = UnixStream::connect(path).await?;
            debug!(path, "PTY transport opened (unix socket)");
            Ok(PtyTransport::Socket(stream))
        } else {
            let fd = Self::open_pty_fd(path)?;
            debug!(path, "PTY transport opened (PTY)");
            Ok(PtyTransport::Fd(fd))
        }
    }

    fn open_pty_fd(path: &str) -> Result<tokio::io::unix::AsyncFd<OwnedFd>, TransportError> {
        use std::fs::OpenOptions;

        let file = OpenOptions::new().read(true).write(true).open(path)?;
        let raw_fd = file.as_raw_fd();

        // Set raw mode on the PTY and non-blocking I/O
        unsafe {
            let mut termios: libc::termios = std::mem::zeroed();
            if libc::tcgetattr(raw_fd, &mut termios) == 0 {
                libc::cfmakeraw(&mut termios);
                libc::tcsetattr(raw_fd, libc::TCSANOW, &termios);
            }
            let flags = libc::fcntl(raw_fd, libc::F_GETFL);
            libc::fcntl(raw_fd, libc::F_SETFL, flags | libc::O_NONBLOCK);
        }

        let owned: OwnedFd = unsafe { OwnedFd::from_raw_fd(raw_fd) };
        std::mem::forget(file);

        tokio::io::unix::AsyncFd::new(owned).map_err(TransportError::Io)
    }
}

#[async_trait]
impl Transport for PtyTransport {
    async fn recv(&mut self) -> Result<Option<Vec<u8>>, TransportError> {
        let mut buf = vec![0u8; FRAME_SIZE];

        match self {
            PtyTransport::Socket(stream) => {
                let mut pos = 0;
                while pos < FRAME_SIZE {
                    match stream.read(&mut buf[pos..]).await {
                        Ok(0) => return Ok(None),
                        Ok(n) => pos += n,
                        Err(e) => return Err(TransportError::Io(e)),
                    }
                }
            }
            PtyTransport::Fd(fd) => {
                let mut pos = 0;
                while pos < FRAME_SIZE {
                    let mut guard = fd.readable().await.map_err(TransportError::Io)?;

                    loop {
                        match guard.try_io(|inner| {
                            let raw = inner.as_raw_fd();
                            let ptr = buf[pos..].as_mut_ptr() as *mut libc::c_void;
                            let len = FRAME_SIZE - pos;
                            let n = unsafe { libc::read(raw, ptr, len) };
                            if n < 0 {
                                Err(std::io::Error::last_os_error())
                            } else {
                                Ok(n as usize)
                            }
                        }) {
                            Ok(Ok(0)) => return Ok(None),
                            Ok(Ok(n)) => {
                                pos += n;
                                if pos >= FRAME_SIZE {
                                    break;
                                }
                                continue;
                            }
                            Ok(Err(e)) if e.kind() == std::io::ErrorKind::WouldBlock => break,
                            Ok(Err(e)) => return Err(TransportError::Io(e)),
                            Err(_would_block) => break,
                        }
                    }

                    if pos > 0 && pos < FRAME_SIZE {
                        tokio::time::sleep(tokio::time::Duration::from_millis(5)).await;
                    }
                }
            }
        }

        Ok(Some(buf))
    }

    async fn send(&mut self, data: &[u8]) -> Result<(), TransportError> {
        match self {
            PtyTransport::Socket(stream) => {
                stream.write_all(data).await?;
                stream.flush().await?;
            }
            PtyTransport::Fd(fd) => {
                let mut written = 0;
                while written < data.len() {
                    let mut guard = fd.writable().await.map_err(TransportError::Io)?;
                    match guard.try_io(|inner| {
                        let raw = inner.as_raw_fd();
                        let ptr = data[written..].as_ptr() as *const libc::c_void;
                        let len = data.len() - written;
                        let n = unsafe { libc::write(raw, ptr, len) };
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
            }
        }
        Ok(())
    }

    async fn shutdown(&mut self) -> Result<(), TransportError> {
        debug!("PTY transport shutting down");
        Ok(())
    }
}
