use std::sync::Arc;

use anyhow::Result;
use clap::Parser;
use tracing::{error, info, warn};

use es_bmcd_ng::commands::board_info::BoardInfoHandler;
use es_bmcd_ng::commands::board_status::BoardStatusHandler;
use es_bmcd_ng::commands::keepalive::KeepaliveHandler;
use es_bmcd_ng::commands::led::LedHandler;
use es_bmcd_ng::commands::power::{PowerOffHandler, RebootColdHandler, RebootWarmHandler};
use es_bmcd_ng::commands::power_info::PowerInfoHandler;
use es_bmcd_ng::commands::pvt_info::PvtInfoHandler;
use es_bmcd_ng::commands::Dispatcher;
use es_bmcd_ng::hwmon::SysfsHwmonReader;
use es_bmcd_ng::protocol::frame::{Frame, FRAME_SIZE};
use es_bmcd_ng::protocol::types::CmdType;
use es_bmcd_ng::transport::pty::PtyTransport;
use es_bmcd_ng::transport::uart::UartTransport;
use es_bmcd_ng::transport::Transport;

#[derive(Parser)]
#[command(name = "es-bmcd-ng", about = "BMC daemon for EIC7700X ↔ STM32 MCU")]
struct Cli {
    /// UART device path
    #[arg(long, default_value = "/dev/ttyS2")]
    device: String,

    /// UART baud rate
    #[arg(long, default_value_t = 115200)]
    baud: u32,

    /// hwmon sysfs base path
    #[arg(long, default_value = "/sys/class/hwmon")]
    hwmon_path: String,

    /// Use raw PTY I/O instead of serial port (for socat-bridged testing)
    #[arg(long)]
    pty: bool,
}

fn build_dispatcher(hwmon_path: &str) -> Dispatcher {
    let hwmon: Arc<dyn es_bmcd_ng::hwmon::HwmonReader> =
        Arc::new(SysfsHwmonReader::new(hwmon_path));

    let mut dispatcher = Dispatcher::new();
    dispatcher.register(CmdType::Keepalive, Box::new(KeepaliveHandler));
    dispatcher.register(CmdType::PowerOff, Box::new(PowerOffHandler));
    dispatcher.register(CmdType::RebootWarm, Box::new(RebootWarmHandler));
    dispatcher.register(CmdType::ReadBoardInfo, Box::new(BoardInfoHandler));
    dispatcher.register(CmdType::ControlLed, Box::new(LedHandler));
    dispatcher.register(CmdType::PvtInfo, Box::new(PvtInfoHandler::new(hwmon.clone())));
    dispatcher.register(CmdType::BoardStatus, Box::new(BoardStatusHandler));
    dispatcher.register(CmdType::PowerInfo, Box::new(PowerInfoHandler::new(hwmon)));
    dispatcher.register(CmdType::RebootCold, Box::new(RebootColdHandler));
    dispatcher
}

async fn run(cli: Cli) -> Result<()> {
    let mut transport: Box<dyn Transport> = if cli.pty {
        Box::new(PtyTransport::open(&cli.device).await?)
    } else {
        Box::new(UartTransport::open(&cli.device, cli.baud)?)
    };
    let dispatcher = build_dispatcher(&cli.hwmon_path);

    info!(device = %cli.device, baud = cli.baud, "es-bmcd-ng started");

    // Notify systemd we're ready
    let _ = sd_notify::notify(true, &[sd_notify::NotifyState::Ready]);

    let mut shutdown = tokio::signal::unix::signal(tokio::signal::unix::SignalKind::terminate())?;

    loop {
        tokio::select! {
            result = transport.recv() => {
                match result {
                    Ok(Some(data)) => {
                        if data.len() != FRAME_SIZE {
                            warn!(len = data.len(), "unexpected frame size, ignoring");
                            continue;
                        }

                        let raw: [u8; FRAME_SIZE] = data.try_into().unwrap();

                        match Frame::parse(raw) {
                            Ok(mut frame) => {
                                let result = dispatcher.dispatch(&mut frame).await;
                                frame.into_reply(result);
                                if let Err(e) = transport.send(frame.as_bytes()).await {
                                    error!(%e, "failed to send reply");
                                }
                            }
                            Err(e) => {
                                warn!(%e, "frame validation failed");
                                if tracing::enabled!(tracing::Level::DEBUG) {
                                    tracing::debug!(hex = %hex::encode(&raw), "corrupt frame");
                                }
                                let reply = Frame::make_error_reply(raw);
                                if let Err(e) = transport.send(reply.as_bytes()).await {
                                    error!(%e, "failed to send error reply");
                                }
                            }
                        }

                        // Feed systemd watchdog (natural heartbeat from MCU keepalive every ~6s)
                        let _ = sd_notify::notify(false, &[sd_notify::NotifyState::Watchdog]);
                    }
                    Ok(None) => {
                        info!("transport closed (EOF)");
                        break;
                    }
                    Err(e) => {
                        error!(%e, "transport recv error");
                        break;
                    }
                }
            }
            _ = shutdown.recv() => {
                info!("received SIGTERM, shutting down");
                break;
            }
            _ = tokio::signal::ctrl_c() => {
                info!("received SIGINT, shutting down");
                break;
            }
        }
    }

    transport.shutdown().await?;
    let _ = sd_notify::notify(true, &[sd_notify::NotifyState::Stopping]);
    info!("es-bmcd-ng stopped");
    Ok(())
}

#[tokio::main]
async fn main() {
    let cli = Cli::parse();

    tracing_subscriber::fmt()
        .with_env_filter(
            tracing_subscriber::EnvFilter::try_from_default_env()
                .unwrap_or_else(|_| "es_bmcd_ng=info".parse().unwrap()),
        )
        .init();

    if let Err(e) = run(cli).await {
        error!(%e, "es-bmcd-ng exited with error");
        std::process::exit(1);
    }
}
