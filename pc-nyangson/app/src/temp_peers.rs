//! 임시 출발지 IP 허용 (TTL · 메모리 전용 · 전용 Bearer 토큰 해시 · 읽기 전용 기본)
//! - 상시 바인딩(owner_only / bound_peer_ips) 설정 파일은 절대 수정하지 않는다.
//! - 프로세스 재시작 시 모든 임시 허용이 자동 소멸한다(fail-closed).
//! - 생성 직후 반환한 1회용 원문 토큰은 저장하지 않고 SHA-256 해시만 보관한다.
//! - 0.0.0.0/0, ::/0 같은 전체 공개 대역은 실수 방지를 위해 거부한다.

use serde_json::{json, Value};
use std::net::IpAddr;
use std::sync::atomic::{AtomicU64, Ordering};
use std::sync::Mutex;

const MAX_ACTIVE_GRANTS: usize = 12;
const MIN_TTL_MINUTES: u64 = 1;
const MAX_TTL_MINUTES: u64 = 7 * 24 * 60; // 최대 7일

static SEQ: AtomicU64 = AtomicU64::new(1);
static GRANTS: Mutex<Vec<TempGrant>> = Mutex::new(Vec::new());

#[derive(Clone)]
struct TempGrant {
    id: String,
    label: String,
    cidr: String,
    token_sha256: String,
    read_only: bool,
    created_at: u64,
    expires_at: u64,
    uses: u64,
    last_used_at: Option<u64>,
    last_peer_ip: Option<String>,
}

#[derive(Clone, Debug, PartialEq, Eq)]
pub struct TempAuth {
    pub id: String,
    pub label: String,
    pub read_only: bool,
}

fn digest_eq(a: &str, b: &str) -> bool {
    if a.len() != b.len() {
        return false;
    }
    a.bytes()
        .zip(b.bytes())
        .fold(0u8, |acc, (x, y)| acc | (x ^ y))
        == 0
}

/// IP 또는 CIDR 검증·정규화. 0.0.0.0/0, ::/0 전체 공개는 거부한다.
pub fn validate_cidr(raw: &str) -> Result<String, String> {
    let t = raw.trim();
    if t.is_empty() {
        return Err("ip_required".into());
    }
    if let Some((addr_s, bits_s)) = t.split_once('/') {
        let addr: IpAddr = addr_s.trim().parse().map_err(|_| "invalid_ip_address".to_string())?;
        let bits: u8 = bits_s.trim().parse().map_err(|_| "invalid_cidr_prefix".to_string())?;
        match addr {
            IpAddr::V4(v4) => {
                if bits == 0 || bits > 32 {
                    return Err("cidr_prefix_must_be_1_to_32".into());
                }
                if bits < 8 {
                    return Err("cidr_too_broad_min_prefix_8".into());
                }
                Ok(format!("{}/{}", v4, bits))
            }
            IpAddr::V6(v6) => {
                if bits == 0 || bits > 128 {
                    return Err("cidr_prefix_must_be_1_to_128".into());
                }
                if bits < 32 {
                    return Err("cidr_too_broad_min_prefix_32".into());
                }
                Ok(format!("{}/{}", v6, bits))
            }
        }
    } else {
        let addr: IpAddr = t.parse().map_err(|_| "invalid_ip_address".to_string())?;
        Ok(addr.to_string())
    }
}

pub fn ip_matches_cidr(ip: &IpAddr, entry: &str) -> bool {
    if let Some((addr_s, bits_s)) = entry.split_once('/') {
        let (Ok(net), Ok(bits)) = (addr_s.parse::<IpAddr>(), bits_s.parse::<u8>()) else {
            return false;
        };
        match (ip, net) {
            (IpAddr::V4(a), IpAddr::V4(n)) if bits <= 32 => {
                let mask = if bits == 0 {
                    0u32
                } else {
                    u32::MAX << (32 - bits)
                };
                (u32::from(*a) & mask) == (u32::from(n) & mask)
            }
            (IpAddr::V6(a), IpAddr::V6(n)) if bits <= 128 => {
                let mask = if bits == 0 {
                    0u128
                } else {
                    u128::MAX << (128 - bits)
                };
                (u128::from(*a) & mask) == (u128::from(n) & mask)
            }
            _ => false,
        }
    } else {
        entry.parse::<IpAddr>().map(|a| &a == ip).unwrap_or(false)
    }
}

fn prune_locked(list: &mut Vec<TempGrant>, now_sec: u64) {
    list.retain(|g| g.expires_at > now_sec);
}

fn clean_label(raw: &str) -> String {
    let s: String = raw
        .trim()
        .chars()
        .filter(|c| !c.is_control())
        .take(48)
        .collect();
    if s.is_empty() {
        "임시 AI".to_string()
    } else {
        s
    }
}

/// 임시 출발지 허용 추가. 반환값: (id, normalized_cidr, label, expires_at, read_only)
pub fn add_grant(
    raw_cidr: &str,
    raw_label: &str,
    ttl_minutes: u64,
    read_only: bool,
    token_sha256: String,
    now_sec: u64,
) -> Result<Value, String> {
    let cidr = validate_cidr(raw_cidr)?;
    let ttl = ttl_minutes.clamp(MIN_TTL_MINUTES, MAX_TTL_MINUTES);
    let label = clean_label(raw_label);
    let mut g = GRANTS.lock().unwrap();
    prune_locked(&mut g, now_sec);
    if g.len() >= MAX_ACTIVE_GRANTS {
        return Err(format!("too_many_temp_peers: 최대 {}개", MAX_ACTIVE_GRANTS));
    }
    let id = format!("tp_{}", SEQ.fetch_add(1, Ordering::Relaxed));
    let expires_at = now_sec.saturating_add(ttl.saturating_mul(60));
    g.push(TempGrant {
        id: id.clone(),
        label: label.clone(),
        cidr: cidr.clone(),
        token_sha256,
        read_only,
        created_at: now_sec,
        expires_at,
        uses: 0,
        last_used_at: None,
        last_peer_ip: None,
    });
    Ok(json!({
        "id": id,
        "cidr": cidr,
        "label": label,
        "read_only": read_only,
        "created_at": now_sec,
        "expires_at": expires_at,
        "ttl_minutes": ttl,
    }))
}

pub fn revoke_grant(id: &str) -> bool {
    let mut g = GRANTS.lock().unwrap();
    let before = g.len();
    g.retain(|item| item.id != id);
    g.len() < before
}

pub fn active_count(now_sec: u64) -> usize {
    let mut g = GRANTS.lock().unwrap();
    prune_locked(&mut g, now_sec);
    g.len()
}

pub fn list_grants(now_sec: u64) -> Vec<Value> {
    let mut g = GRANTS.lock().unwrap();
    prune_locked(&mut g, now_sec);
    g.iter()
        .map(|item| {
            json!({
                "id": item.id,
                "label": item.label,
                "cidr": item.cidr,
                "read_only": item.read_only,
                "created_at": item.created_at,
                "expires_at": item.expires_at,
                "remaining_sec": item.expires_at.saturating_sub(now_sec),
                "uses": item.uses,
                "last_used_at": item.last_used_at,
                "last_peer_ip": item.last_peer_ip,
            })
        })
        .collect()
}

/// 출발지 IP가 현재 유효한 임시 허용 목록에 포함되는지 여부.
pub fn peer_allowed(ip: &IpAddr, now_sec: u64) -> bool {
    let mut g = GRANTS.lock().unwrap();
    prune_locked(&mut g, now_sec);
    g.iter().any(|item| ip_matches_cidr(ip, &item.cidr))
}

/// 임시 허용 IP + 해당 항목의 전용 토큰 해시가 둘 다 일치할 때만 인증 성공.
/// 다른 항목의 토큰이나 영구 토큰으로는 절대 통과하지 못한다.
pub fn authenticate(ip: &IpAddr, token_sha256: &str, now_sec: u64) -> Option<TempAuth> {
    let mut g = GRANTS.lock().unwrap();
    prune_locked(&mut g, now_sec);
    for item in g.iter_mut() {
        if ip_matches_cidr(ip, &item.cidr) && digest_eq(&item.token_sha256, token_sha256) {
            item.uses = item.uses.saturating_add(1);
            item.last_used_at = Some(now_sec);
            item.last_peer_ip = Some(ip.to_string());
            return Some(TempAuth {
                id: item.id.clone(),
                label: item.label.clone(),
                read_only: item.read_only,
            });
        }
    }
    None
}

#[cfg(test)]
pub fn clear_for_test() {
    GRANTS.lock().unwrap().clear();
}
