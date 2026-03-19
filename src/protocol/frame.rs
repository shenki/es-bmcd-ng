use super::types::{CmdResult, CmdType, MsgType};

pub const FRAME_SIZE: usize = 267;
pub const HEADER_MAGIC: [u8; 4] = [0x55, 0xAA, 0x5A, 0xA5];
pub const TAIL_MAGIC: [u8; 4] = [0xBA, 0xBD, 0xBA, 0xBD];
pub const PAYLOAD_OFFSET: usize = 12;
pub const PAYLOAD_MAX: usize = 250;
pub const CHECKSUM_OFFSET: usize = 262;
pub const TAIL_OFFSET: usize = 263;

#[derive(Debug, Clone)]
pub struct Frame {
    pub buf: [u8; FRAME_SIZE],
}

#[derive(Debug, thiserror::Error)]
pub enum FrameError {
    #[error("bad header magic: {0:#010x}")]
    BadHeader(u32),
    #[error("bad tail magic: {0:#010x}")]
    BadTail(u32),
    #[error("checksum mismatch: computed {computed:#04x}, got {got:#04x}")]
    BadChecksum { computed: u8, got: u8 },
}

impl Frame {
    /// Parse and validate a 267-byte buffer.
    pub fn parse(buf: [u8; FRAME_SIZE]) -> Result<Self, FrameError> {
        // Check header magic (LE u32)
        let header = u32::from_le_bytes([buf[0], buf[1], buf[2], buf[3]]);
        if header != 0xA55AAA55 {
            return Err(FrameError::BadHeader(header));
        }

        // Check tail magic (LE u32)
        let tail = u32::from_le_bytes([
            buf[TAIL_OFFSET],
            buf[TAIL_OFFSET + 1],
            buf[TAIL_OFFSET + 2],
            buf[TAIL_OFFSET + 3],
        ]);
        if tail != 0xBDBABDBA {
            return Err(FrameError::BadTail(tail));
        }

        // Verify checksum
        let computed = compute_checksum(&buf);
        if computed != buf[CHECKSUM_OFFSET] {
            return Err(FrameError::BadChecksum {
                computed,
                got: buf[CHECKSUM_OFFSET],
            });
        }

        Ok(Frame { buf })
    }

    /// Wrap a raw buffer without validation (for building error replies from corrupt frames).
    pub fn from_raw_unchecked(buf: [u8; FRAME_SIZE]) -> Self {
        Frame { buf }
    }

    pub fn msg_type(&self) -> u8 {
        self.buf[8]
    }

    pub fn cmd_type_raw(&self) -> u8 {
        self.buf[9]
    }

    pub fn cmd_type(&self) -> Result<CmdType, u8> {
        CmdType::try_from(self.buf[9])
    }

    pub fn data_len(&self) -> u8 {
        self.buf[11]
    }

    pub fn payload(&self) -> &[u8] {
        let len = self.buf[11] as usize;
        &self.buf[PAYLOAD_OFFSET..PAYLOAD_OFFSET + len.min(PAYLOAD_MAX)]
    }

    pub fn payload_mut(&mut self) -> &mut [u8; PAYLOAD_MAX] {
        (&mut self.buf[PAYLOAD_OFFSET..PAYLOAD_OFFSET + PAYLOAD_MAX])
            .try_into()
            .unwrap()
    }

    /// Convert this request frame into a reply, setting cmd_result and recalculating checksum.
    pub fn into_reply(&mut self, result: CmdResult) {
        self.buf[8] = MsgType::Reply as u8;
        self.buf[10] = result as u8;
        self.buf[CHECKSUM_OFFSET] = compute_checksum(&self.buf);
    }

    /// Build an error reply from a (possibly corrupt) raw buffer.
    pub fn make_error_reply(mut buf: [u8; FRAME_SIZE]) -> Self {
        buf[8] = MsgType::Reply as u8;
        buf[10] = CmdResult::Error as u8;
        buf[CHECKSUM_OFFSET] = compute_checksum(&buf);
        Frame { buf }
    }

    pub fn as_bytes(&self) -> &[u8; FRAME_SIZE] {
        &self.buf
    }
}

/// XOR checksum: msg_type ^ cmd_type ^ data_len ^ payload[0..data_len]
fn compute_checksum(buf: &[u8; FRAME_SIZE]) -> u8 {
    let mut cksum = buf[8] ^ buf[9] ^ buf[11];
    let data_len = buf[11] as usize;
    for i in 0..data_len.min(PAYLOAD_MAX) {
        cksum ^= buf[PAYLOAD_OFFSET + i];
    }
    cksum
}

#[cfg(test)]
mod tests {
    use super::*;

    fn make_request(cmd: u8, payload: &[u8]) -> [u8; FRAME_SIZE] {
        let mut buf = [0u8; FRAME_SIZE];
        // Header
        buf[0..4].copy_from_slice(&HEADER_MAGIC);
        // msg_type = REQUEST
        buf[8] = 0x01;
        // cmd_type
        buf[9] = cmd;
        // data_len
        buf[11] = payload.len() as u8;
        // payload
        buf[PAYLOAD_OFFSET..PAYLOAD_OFFSET + payload.len()].copy_from_slice(payload);
        // Tail
        buf[TAIL_OFFSET..TAIL_OFFSET + 4].copy_from_slice(&TAIL_MAGIC);
        // Checksum
        buf[CHECKSUM_OFFSET] = compute_checksum(&buf);
        buf
    }

    #[test]
    fn parse_valid_keepalive() {
        let buf = make_request(0x00, &[]);
        let frame = Frame::parse(buf).unwrap();
        assert_eq!(frame.msg_type(), 0x01);
        assert_eq!(frame.cmd_type(), Ok(CmdType::Keepalive));
        assert_eq!(frame.data_len(), 0);
    }

    #[test]
    fn roundtrip_reply() {
        let buf = make_request(0x05, &[0x01, 0x02, 0x03]);
        let mut frame = Frame::parse(buf).unwrap();
        frame.into_reply(CmdResult::Success);
        // Re-parse the reply
        let reply = Frame::parse(frame.buf).unwrap();
        assert_eq!(reply.msg_type(), MsgType::Reply as u8);
        assert_eq!(reply.buf[10], CmdResult::Success as u8);
        assert_eq!(reply.cmd_type_raw(), 0x05);
        assert_eq!(reply.data_len(), 3);
    }

    #[test]
    fn bad_header() {
        let mut buf = make_request(0x00, &[]);
        buf[0] = 0x00;
        assert!(matches!(Frame::parse(buf), Err(FrameError::BadHeader(_))));
    }

    #[test]
    fn bad_tail() {
        let mut buf = make_request(0x00, &[]);
        buf[TAIL_OFFSET] = 0x00;
        assert!(matches!(Frame::parse(buf), Err(FrameError::BadTail(_))));
    }

    #[test]
    fn bad_checksum() {
        let mut buf = make_request(0x00, &[]);
        buf[CHECKSUM_OFFSET] ^= 0xFF;
        assert!(matches!(
            Frame::parse(buf),
            Err(FrameError::BadChecksum { .. })
        ));
    }

    #[test]
    fn error_reply_from_corrupt() {
        let mut buf = [0xFFu8; FRAME_SIZE];
        buf[8] = 0x01;
        buf[9] = 0x05;
        buf[11] = 0;
        let reply = Frame::make_error_reply(buf);
        assert_eq!(reply.msg_type(), MsgType::Reply as u8);
        assert_eq!(reply.buf[10], CmdResult::Error as u8);
        // Should re-parse with valid checksum (header/tail still wrong though)
    }

    #[test]
    fn payload_write_and_read() {
        let buf = make_request(0x05, &[0; 12]);
        let mut frame = Frame::parse(buf).unwrap();
        frame.payload_mut()[0..4].copy_from_slice(&42u32.to_le_bytes());
        frame.into_reply(CmdResult::Success);
        let reply = Frame::parse(frame.buf).unwrap();
        let val = u32::from_le_bytes(reply.payload()[0..4].try_into().unwrap());
        assert_eq!(val, 42);
    }
}
