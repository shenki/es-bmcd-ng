use std::path::{Path, PathBuf};

use anyhow::Result;
use async_trait::async_trait;
use tracing::{debug, warn};

/// Abstracts hwmon sysfs access for testability.
#[async_trait]
pub trait HwmonReader: Send + Sync {
    /// Find a hwmon device by its `label` file content, then read a sensor file.
    /// Returns 0xFFFFFFFF if the device or sensor is not found.
    async fn read_sensor(&self, label: &str, sensor_file: &str) -> u32;
}

pub struct SysfsHwmonReader {
    base_path: PathBuf,
}

impl SysfsHwmonReader {
    pub fn new(base_path: impl Into<PathBuf>) -> Self {
        Self {
            base_path: base_path.into(),
        }
    }
}

#[async_trait]
impl HwmonReader for SysfsHwmonReader {
    async fn read_sensor(&self, label: &str, sensor_file: &str) -> u32 {
        match find_sensor(&self.base_path, label, sensor_file).await {
            Ok(val) => val,
            Err(e) => {
                warn!(label, sensor_file, %e, "hwmon sensor read failed");
                0xFFFFFFFF
            }
        }
    }
}

async fn find_sensor(base: &Path, target_label: &str, sensor_file: &str) -> Result<u32> {
    let mut entries = tokio::fs::read_dir(base).await?;

    while let Some(entry) = entries.next_entry().await? {
        let path = entry.path();
        let label_path = path.join("label");

        if let Ok(contents) = tokio::fs::read_to_string(&label_path).await {
            if contents.trim() == target_label {
                let sensor_path = path.join(sensor_file);
                let value_str = tokio::fs::read_to_string(&sensor_path).await?;
                let value: u32 = value_str.trim().parse()?;
                debug!(%target_label, %sensor_file, value, "hwmon sensor read");
                return Ok(value);
            }
        }
    }

    debug!(%target_label, "hwmon device not found, returning 0xFFFFFFFF");
    Ok(0xFFFFFFFF)
}

#[cfg(test)]
mod tests {
    use super::*;
    use tempfile::TempDir;

    async fn setup_hwmon(dir: &Path, name: &str, label: &str, files: &[(&str, &str)]) {
        let hwmon_dir = dir.join(name);
        tokio::fs::create_dir_all(&hwmon_dir).await.unwrap();
        tokio::fs::write(hwmon_dir.join("label"), format!("{}\n", label))
            .await
            .unwrap();
        for (file, value) in files {
            tokio::fs::write(hwmon_dir.join(file), format!("{}\n", value))
                .await
                .unwrap();
        }
    }

    #[tokio::test]
    async fn read_existing_sensor() {
        let tmp = TempDir::new().unwrap();
        setup_hwmon(
            tmp.path(),
            "hwmon0",
            "CPU Core Temperature",
            &[("temp1_input", "45000")],
        )
        .await;

        let reader = SysfsHwmonReader::new(tmp.path());
        assert_eq!(
            reader
                .read_sensor("CPU Core Temperature", "temp1_input")
                .await,
            45000
        );
    }

    #[tokio::test]
    async fn missing_label_returns_sentinel() {
        let tmp = TempDir::new().unwrap();
        setup_hwmon(
            tmp.path(),
            "hwmon0",
            "something_else",
            &[("temp1_input", "1000")],
        )
        .await;

        let reader = SysfsHwmonReader::new(tmp.path());
        assert_eq!(
            reader
                .read_sensor("CPU Core Temperature", "temp1_input")
                .await,
            0xFFFFFFFF
        );
    }

    #[tokio::test]
    async fn empty_base_returns_sentinel() {
        let tmp = TempDir::new().unwrap();
        let reader = SysfsHwmonReader::new(tmp.path());
        assert_eq!(reader.read_sensor("FAN", "fan1_input").await, 0xFFFFFFFF);
    }
}
