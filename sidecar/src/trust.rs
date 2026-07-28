// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

//! The trust store: a small JSON file that, on the listener, *is* the allowlist.
//!
//! A peer is admitted only if its NodeId is present and not revoked. This is the
//! whole authentication system: there are no bearer tokens, the NodeId is the
//! credential. See docs/specs/transport.md section 5.

use std::path::{Path, PathBuf};
use std::time::{SystemTime, UNIX_EPOCH};

use anyhow::{Context, Result};
use serde::{Deserialize, Serialize};

use crate::fsync_dir;

/// The on-disk trust document, versioned and sorted by `node_id`.
#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct TrustDoc {
    /// Schema version of the trust file.
    pub version: u32,
    /// Trusted peers, sorted by `node_id` for stable diffs.
    pub peers: Vec<Peer>,
}

impl Default for TrustDoc {
    fn default() -> Self {
        Self {
            version: 1,
            peers: Vec::new(),
        }
    }
}

/// A single trusted (or revoked) peer entry.
#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct Peer {
    /// The peer's NodeId, lowercase hex.
    pub node_id: String,
    /// Human label set at pairing time.
    pub label: String,
    /// The peer's role at pairing time (`dialer` or `listener`).
    pub role: String,
    /// Unix seconds when the peer was added.
    pub added_at: i64,
    /// The pairing method tag (forward compatibility).
    pub added_via: String,
    /// Whether this peer has been revoked.
    pub revoked: bool,
    /// Unix seconds when revoked, if any.
    pub revoked_at: Option<i64>,
    /// Unix seconds this peer was last admitted on a connection, if ever.
    ///
    /// Absent on a peer that has only ever been paired, and absent in trust files
    /// written before the field existed, so it defaults rather than failing the
    /// parse (transport spec 5.5).
    #[serde(default)]
    pub last_seen: Option<i64>,
}

/// How stale `last_seen` may get before a connection rewrites the trust file.
///
/// Every admitted connection would otherwise fsync the file, and a client that
/// reconnects in a tight loop would turn a display detail into disk churn. A device
/// list that is up to a minute behind reads the same to a human.
const TOUCH_COALESCE_S: i64 = 60;

/// A loaded trust store bound to its file path.
#[derive(Debug)]
pub struct TrustStore {
    path: PathBuf,
    doc: TrustDoc,
}

impl TrustStore {
    /// Load the trust store from `path`, treating an absent file as empty.
    pub fn load(path: &Path) -> Result<Self> {
        let doc = if path.exists() {
            let text = std::fs::read_to_string(path)
                .with_context(|| format!("reading {}", path.display()))?;
            serde_json::from_str(&text).with_context(|| format!("parsing {}", path.display()))?
        } else {
            TrustDoc::default()
        };
        Ok(Self {
            path: path.to_path_buf(),
            doc,
        })
    }

    /// Whether a NodeId is admitted: present and not revoked.
    pub fn is_allowed(&self, node_id: &str) -> bool {
        self.doc
            .peers
            .iter()
            .any(|p| p.node_id == node_id && !p.revoked)
    }

    /// Whether a NodeId is present but revoked (distinct from simply unknown).
    pub fn is_revoked(&self, node_id: &str) -> bool {
        self.doc
            .peers
            .iter()
            .any(|p| p.node_id == node_id && p.revoked)
    }

    /// Add or refresh a trusted peer, then persist.
    pub fn add(&mut self, node_id: &str, label: &str, role: &str, added_via: &str) -> Result<()> {
        let now = unix_now();
        if let Some(existing) = self.doc.peers.iter_mut().find(|p| p.node_id == node_id) {
            existing.label = label.to_string();
            existing.role = role.to_string();
            existing.added_via = added_via.to_string();
            existing.revoked = false;
            existing.revoked_at = None;
        } else {
            self.doc.peers.push(Peer {
                node_id: node_id.to_string(),
                label: label.to_string(),
                role: role.to_string(),
                added_at: now,
                added_via: added_via.to_string(),
                revoked: false,
                revoked_at: None,
                last_seen: None,
            });
        }
        self.doc.peers.sort_by(|a, b| a.node_id.cmp(&b.node_id));
        self.save()
    }

    /// Relabel a trusted peer, then persist. Returns whether one was relabelled.
    ///
    /// Only a live (non-revoked) peer can be relabelled: a revoked entry is kept for
    /// the audit trail, and editing its label would rewrite that record rather than
    /// name a device the user still has (transport spec 5.5).
    pub fn rename(&mut self, node_id: &str, label: &str) -> Result<bool> {
        let Some(peer) = self
            .doc
            .peers
            .iter_mut()
            .find(|p| p.node_id == node_id && !p.revoked)
        else {
            return Ok(false);
        };
        if peer.label == label {
            return Ok(true);
        }
        peer.label = label.to_string();
        self.save()?;
        Ok(true)
    }

    /// Record in memory that a trusted peer was just admitted on a connection.
    ///
    /// Deliberately does no I/O. This runs on the accept path, inside the same lock
    /// that gates admission, and `save` is two fsyncs: doing them here would park a
    /// worker mid-handshake and block every concurrent accept and control RPC behind
    /// the trust lock, on the latency-critical voice path. The caller persists the
    /// change off that path with [`TrustStore::flush`] (transport spec 5.5).
    ///
    /// Returns whether anything changed and is therefore worth persisting: false for
    /// an unknown or revoked peer, and false for a peer already stamped inside
    /// [`TOUCH_COALESCE_S`].
    pub fn mark_seen(&mut self, node_id: &str) -> bool {
        let now = unix_now();
        let Some(peer) = self
            .doc
            .peers
            .iter_mut()
            .find(|p| p.node_id == node_id && !p.revoked)
        else {
            return false;
        };
        // The lower bound matters as much as the upper one: a stamp ahead of the
        // clock (an NTP step, a restored backup, an RTC that lost power) would
        // otherwise make every later admission look coalesced and freeze `last_seen`
        // at the future value until the clock caught up.
        if peer
            .last_seen
            .is_some_and(|at| at <= now && now - at < TOUCH_COALESCE_S)
        {
            return false;
        }
        peer.last_seen = Some(now);
        true
    }

    /// Persist the document as it currently stands.
    ///
    /// The partner to [`TrustStore::mark_seen`]: the in-memory store is what
    /// `trust.list` reads, so the write only has to make the stamp survive a restart
    /// and can happen off the accept path.
    pub fn flush(&self) -> Result<()> {
        self.save()
    }

    /// Revoke a peer by NodeId. Returns whether a matching peer was found.
    pub fn revoke(&mut self, node_id: &str) -> Result<bool> {
        let Some(peer) = self.doc.peers.iter_mut().find(|p| p.node_id == node_id) else {
            return Ok(false);
        };
        peer.revoked = true;
        peer.revoked_at = Some(unix_now());
        self.save()?;
        Ok(true)
    }

    /// The trusted (non-revoked) peers.
    pub fn list(&self) -> Vec<&Peer> {
        self.doc.peers.iter().filter(|p| !p.revoked).collect()
    }

    /// Durably and atomically persist the trust document with `0600`
    /// permissions.
    ///
    /// The temp file is written, `fsync`'d, chmod'd, and renamed over the target;
    /// the parent directory is then `fsync`'d so the rename itself survives a
    /// crash. `rename` alone gives atomic visibility but not durability, so
    /// without the syncs a power loss right after a revocation could revert the
    /// file and silently re-admit the peer (transport spec 5.1, 5.3).
    fn save(&self) -> Result<()> {
        if let Some(parent) = self.path.parent() {
            if !parent.as_os_str().is_empty() {
                std::fs::create_dir_all(parent)
                    .with_context(|| format!("creating trust directory {}", parent.display()))?;
            }
        }
        let text = serde_json::to_string_pretty(&self.doc).context("serializing trust store")?;
        let tmp = self.path.with_extension("tmp");
        {
            use std::io::Write;
            let mut file = std::fs::File::create(&tmp)
                .with_context(|| format!("creating {}", tmp.display()))?;
            file.write_all(text.as_bytes())
                .with_context(|| format!("writing {}", tmp.display()))?;
            file.sync_all()
                .with_context(|| format!("fsync {}", tmp.display()))?;
        }
        set_owner_only(&tmp)?;
        std::fs::rename(&tmp, &self.path)
            .with_context(|| format!("renaming into {}", self.path.display()))?;
        if let Some(parent) = self.path.parent() {
            fsync_dir(parent);
        }
        Ok(())
    }
}

fn unix_now() -> i64 {
    SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map(|d| d.as_secs() as i64)
        .unwrap_or(0)
}

#[cfg(unix)]
fn set_owner_only(path: &Path) -> Result<()> {
    use std::os::unix::fs::PermissionsExt;
    std::fs::set_permissions(path, std::fs::Permissions::from_mode(0o600))
        .with_context(|| format!("chmod 0600 {}", path.display()))
}

#[cfg(not(unix))]
fn set_owner_only(_path: &Path) -> Result<()> {
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn unknown_peer_is_not_allowed() {
        let dir = tempfile::tempdir().unwrap();
        let store = TrustStore::load(&dir.path().join("trust.json")).unwrap();
        assert!(!store.is_allowed("a91c7f"));
        assert!(!store.is_revoked("a91c7f"));
    }

    #[test]
    fn added_peer_is_allowed_and_persists() {
        let dir = tempfile::tempdir().unwrap();
        let mut store = TrustStore::load(&dir.path().join("trust.json")).unwrap();
        store
            .add("a91c7f", "Pixel 8", "dialer", "pair-sas-v1")
            .unwrap();
        assert!(store.is_allowed("a91c7f"));

        let reloaded = TrustStore::load(&dir.path().join("trust.json")).unwrap();
        assert!(reloaded.is_allowed("a91c7f"));
        assert_eq!(reloaded.list().len(), 1);
    }

    #[test]
    fn revoked_peer_is_blocked_and_distinguished() {
        let dir = tempfile::tempdir().unwrap();
        let mut store = TrustStore::load(&dir.path().join("trust.json")).unwrap();
        store
            .add("a91c7f", "Pixel 8", "dialer", "pair-sas-v1")
            .unwrap();
        assert!(store.revoke("a91c7f").unwrap());
        assert!(!store.is_allowed("a91c7f"));
        assert!(store.is_revoked("a91c7f"));
        assert!(store.list().is_empty());
    }

    #[test]
    fn renaming_sets_the_label_and_persists() {
        let dir = tempfile::tempdir().unwrap();
        let path = dir.path().join("trust.json");
        let mut store = TrustStore::load(&path).unwrap();
        store
            .add("a91c7f", "Pixel 8", "dialer", "pair-sas-v1")
            .unwrap();
        assert!(store.rename("a91c7f", "Work phone").unwrap());

        let reloaded = TrustStore::load(&path).unwrap();
        assert_eq!(reloaded.list()[0].label, "Work phone");
    }

    #[test]
    fn renaming_an_unknown_or_revoked_peer_reports_false() {
        let dir = tempfile::tempdir().unwrap();
        let mut store = TrustStore::load(&dir.path().join("trust.json")).unwrap();
        assert!(!store.rename("deadbeef", "Nope").unwrap());

        store
            .add("a91c7f", "Pixel 8", "dialer", "pair-sas-v1")
            .unwrap();
        store.revoke("a91c7f").unwrap();
        assert!(!store.rename("a91c7f", "Old phone").unwrap());
    }

    #[test]
    fn a_fresh_peer_has_no_last_seen() {
        let dir = tempfile::tempdir().unwrap();
        let mut store = TrustStore::load(&dir.path().join("trust.json")).unwrap();
        store
            .add("a91c7f", "Pixel 8", "dialer", "pair-sas-v1")
            .unwrap();
        assert_eq!(store.list()[0].last_seen, None);
    }

    #[test]
    fn marking_seen_records_last_seen_and_flushing_persists_it() {
        let dir = tempfile::tempdir().unwrap();
        let path = dir.path().join("trust.json");
        let mut store = TrustStore::load(&path).unwrap();
        store
            .add("a91c7f", "Pixel 8", "dialer", "pair-sas-v1")
            .unwrap();
        assert!(store.mark_seen("a91c7f"));
        // In memory immediately, which is what `trust.list` reads.
        assert!(store.list()[0].last_seen.is_some());

        store.flush().unwrap();
        let reloaded = TrustStore::load(&path).unwrap();
        assert!(reloaded.list()[0].last_seen.is_some());
    }

    #[test]
    fn a_second_mark_inside_the_window_needs_no_write() {
        let dir = tempfile::tempdir().unwrap();
        let mut store = TrustStore::load(&dir.path().join("trust.json")).unwrap();
        store
            .add("a91c7f", "Pixel 8", "dialer", "pair-sas-v1")
            .unwrap();
        assert!(store.mark_seen("a91c7f"));
        assert!(!store.mark_seen("a91c7f"));
    }

    #[test]
    fn a_last_seen_ahead_of_the_clock_is_replaced_not_coalesced() {
        let dir = tempfile::tempdir().unwrap();
        let path = dir.path().join("trust.json");
        let ahead = unix_now() + 86_400;
        std::fs::write(
            &path,
            format!(
                r#"{{"version":1,"peers":[{{"node_id":"a91c7f","label":"Pixel 8","role":"dialer",
                "added_at":1782931200,"added_via":"pair-sas-v1","revoked":false,"revoked_at":null,
                "last_seen":{ahead}}}]}}"#
            ),
        )
        .unwrap();
        let mut store = TrustStore::load(&path).unwrap();

        // A stamp a day ahead must not suppress every admission for a day.
        assert!(store.mark_seen("a91c7f"));
        assert!(store.list()[0].last_seen.is_some_and(|at| at < ahead));
    }

    #[test]
    fn marking_an_unknown_or_revoked_peer_changes_nothing() {
        let dir = tempfile::tempdir().unwrap();
        let mut store = TrustStore::load(&dir.path().join("trust.json")).unwrap();
        assert!(!store.mark_seen("deadbeef"));

        store
            .add("a91c7f", "Pixel 8", "dialer", "pair-sas-v1")
            .unwrap();
        store.revoke("a91c7f").unwrap();
        assert!(!store.mark_seen("a91c7f"));
    }

    #[test]
    fn a_trust_file_without_last_seen_still_loads() {
        let dir = tempfile::tempdir().unwrap();
        let path = dir.path().join("trust.json");
        std::fs::write(
            &path,
            r#"{"version":1,"peers":[{"node_id":"a91c7f","label":"Pixel 8","role":"dialer",
                "added_at":1782931200,"added_via":"pair-sas-v1","revoked":false,"revoked_at":null}]}"#,
        )
        .unwrap();
        let store = TrustStore::load(&path).unwrap();
        assert_eq!(store.list()[0].last_seen, None);
    }

    #[test]
    fn revoking_unknown_peer_reports_false() {
        let dir = tempfile::tempdir().unwrap();
        let mut store = TrustStore::load(&dir.path().join("trust.json")).unwrap();
        assert!(!store.revoke("deadbeef").unwrap());
    }

    #[cfg(unix)]
    #[test]
    fn trust_file_is_owner_only() {
        use std::os::unix::fs::PermissionsExt;
        let dir = tempfile::tempdir().unwrap();
        let mut store = TrustStore::load(&dir.path().join("trust.json")).unwrap();
        store
            .add("a91c7f", "Pixel 8", "dialer", "pair-sas-v1")
            .unwrap();
        let mode = std::fs::metadata(dir.path().join("trust.json"))
            .unwrap()
            .permissions()
            .mode();
        assert_eq!(mode & 0o777, 0o600);
    }
}
