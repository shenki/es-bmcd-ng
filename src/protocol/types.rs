#[derive(Debug, Clone, Copy, PartialEq, Eq)]
#[repr(u8)]
pub enum MsgType {
    Request = 0x01,
    Reply = 0x02,
    Notify = 0x03,
}

impl TryFrom<u8> for MsgType {
    type Error = u8;
    fn try_from(v: u8) -> Result<Self, u8> {
        match v {
            0x01 => Ok(Self::Request),
            0x02 => Ok(Self::Reply),
            0x03 => Ok(Self::Notify),
            other => Err(other),
        }
    }
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, Hash)]
#[repr(u8)]
pub enum CmdType {
    Keepalive = 0x00,
    PowerOff = 0x01,
    RebootWarm = 0x02,
    ReadBoardInfo = 0x03,
    ControlLed = 0x04,
    PvtInfo = 0x05,
    BoardStatus = 0x06,
    PowerInfo = 0x07,
    RebootCold = 0x08,
}

impl TryFrom<u8> for CmdType {
    type Error = u8;
    fn try_from(v: u8) -> Result<Self, u8> {
        match v {
            0x00 => Ok(Self::Keepalive),
            0x01 => Ok(Self::PowerOff),
            0x02 => Ok(Self::RebootWarm),
            0x03 => Ok(Self::ReadBoardInfo),
            0x04 => Ok(Self::ControlLed),
            0x05 => Ok(Self::PvtInfo),
            0x06 => Ok(Self::BoardStatus),
            0x07 => Ok(Self::PowerInfo),
            0x08 => Ok(Self::RebootCold),
            other => Err(other),
        }
    }
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
#[repr(u8)]
pub enum CmdResult {
    Success = 0x00,
    Error = 0x01,
}
