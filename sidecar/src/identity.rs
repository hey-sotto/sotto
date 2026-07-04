// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

//! Node identity: a persisted ed25519 secret key whose public key is the NodeId.
//!
//! The 32-byte secret is stored as raw bytes (not PEM) so every language client
//! reads the same format. The public NodeId is rendered as lowercase hex on the
//! wire, matching docs/specs/transport.md section 2.5.

use std::path::Path;

use anyhow::{Context, Result};
use data_encoding::HEXLOWER;
use iroh::{PublicKey, SecretKey};

/// Render a NodeId (public key) as lowercase hex.
pub fn node_id_hex(key: &PublicKey) -> String {
    HEXLOWER.encode(key.as_bytes())
}

/// Parse a lowercase-hex NodeId back into a public key.
pub fn parse_node_id_hex(hex: &str) -> Result<PublicKey> {
    let bytes = HEXLOWER
        .decode(hex.as_bytes())
        .context("node_id is not valid hex")?;
    let arr: [u8; 32] = bytes
        .as_slice()
        .try_into()
        .context("node_id must decode to 32 bytes")?;
    PublicKey::from_bytes(&arr).context("node_id is not a valid ed25519 public key")
}

/// Load the persisted secret key from `key_file`, or generate and persist a new
/// one on first start.
///
/// An existing key file must be owner-only (`0600`): the sidecar refuses to start
/// if group or other can read it, matching docs/specs/config-and-secrets.md
/// section 5. A freshly created key is written `0600` atomically, never passing
/// through a world-readable state.
///
/// Arguments:
///     key_file: Path to the raw 32-byte secret key. Its parent directory is
///         created if absent.
pub fn load_or_create_secret_key(key_file: &Path) -> Result<SecretKey> {
    if let Some(parent) = key_file.parent() {
        if !parent.as_os_str().is_empty() {
            std::fs::create_dir_all(parent)
                .with_context(|| format!("creating key directory {}", parent.display()))?;
            // Pin the secrets directory to `0700` so another principal cannot
            // pre-plant a symlink or read what lands there (config-and-secrets.md
            // section 5). `create_dir_all` alone leaves it at the umask.
            secrets_dir_owner_only(parent)?;
        }
    }
    if key_file.exists() {
        ensure_owner_only(key_file)?;
        let bytes =
            std::fs::read(key_file).with_context(|| format!("reading {}", key_file.display()))?;
        let arr: [u8; 32] = bytes
            .as_slice()
            .try_into()
            .with_context(|| format!("{} must be exactly 32 bytes", key_file.display()))?;
        Ok(SecretKey::from_bytes(&arr))
    } else {
        let key = SecretKey::generate();
        write_secret(key_file, &key)?;
        Ok(key)
    }
}

/// Write the secret key atomically and durably, never world-readable. The temp
/// file is created `0600` from the outset (no write-then-chmod window), `fsync`'d,
/// and renamed over the target; the parent directory is then `fsync`'d. The
/// `fsync` closes a crash window where the rename could otherwise leave a
/// zero-length key that fails the 32-byte check on the next start with no
/// self-heal.
fn write_secret(path: &Path, key: &SecretKey) -> Result<()> {
    let tmp = path.with_extension("tmp");
    write_owner_only(&tmp, &key.to_bytes())
        .with_context(|| format!("writing {}", tmp.display()))?;
    std::fs::rename(&tmp, path).with_context(|| format!("renaming into {}", path.display()))?;
    if let Some(parent) = path.parent() {
        crate::fsync_dir(parent);
    }
    Ok(())
}

/// Refuse to proceed if an existing secret key file is readable by group or
/// other. A no-op on platforms without Unix permission bits.
#[cfg(unix)]
fn ensure_owner_only(path: &Path) -> Result<()> {
    use std::os::unix::fs::PermissionsExt;
    let mode = std::fs::metadata(path)
        .with_context(|| format!("stat {}", path.display()))?
        .permissions()
        .mode();
    if mode & 0o077 != 0 {
        anyhow::bail!(
            "{} has insecure permissions {:o}; the secret key must be owner-only (chmod 600)",
            path.display(),
            mode & 0o777
        );
    }
    Ok(())
}

#[cfg(not(unix))]
fn ensure_owner_only(_path: &Path) -> Result<()> {
    Ok(())
}

/// Create a fresh file with `0600` permissions at creation time and write
/// `bytes`, so a secret never exists with looser permissions even briefly.
///
/// The open uses `create_new` (`O_CREAT | O_EXCL`), which refuses both an
/// existing file and a symlink at `path`, so another principal cannot pre-plant a
/// symlink and redirect the key write (config-and-secrets.md section 5). Any
/// stale temp from a prior crash is removed first so the exclusive create still
/// succeeds. The bytes are `fsync`'d before the caller renames the file.
#[cfg(unix)]
fn write_owner_only(path: &Path, bytes: &[u8]) -> Result<()> {
    use std::io::Write;
    use std::os::unix::fs::OpenOptionsExt;
    // Clear any leftover temp so the exclusive create below cannot be defeated by
    // a pre-existing file (a crash between write and rename can leave one).
    let _ = std::fs::remove_file(path);
    let mut file = std::fs::OpenOptions::new()
        .write(true)
        .create_new(true)
        .mode(0o600)
        .open(path)?;
    file.write_all(bytes)?;
    file.sync_all()?;
    Ok(())
}

#[cfg(not(unix))]
fn write_owner_only(path: &Path, bytes: &[u8]) -> Result<()> {
    let _ = std::fs::remove_file(path);
    let mut file = std::fs::OpenOptions::new()
        .write(true)
        .create_new(true)
        .open(path)?;
    std::io::Write::write_all(&mut file, bytes)?;
    file.sync_all()?;
    Ok(())
}

/// Pin a directory to `0700` (owner-only). A no-op on non-Unix platforms.
#[cfg(unix)]
fn secrets_dir_owner_only(dir: &Path) -> Result<()> {
    use std::os::unix::fs::PermissionsExt;
    std::fs::set_permissions(dir, std::fs::Permissions::from_mode(0o700))
        .with_context(|| format!("chmod 0700 {}", dir.display()))
}

#[cfg(not(unix))]
fn secrets_dir_owner_only(_dir: &Path) -> Result<()> {
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn node_id_hex_round_trips() {
        let key = SecretKey::generate();
        let pk = key.public();
        let hex = node_id_hex(&pk);
        assert_eq!(hex.len(), 64);
        assert_eq!(parse_node_id_hex(&hex).unwrap(), pk);
    }

    #[test]
    fn parse_rejects_non_hex_and_wrong_length() {
        assert!(parse_node_id_hex("zz").is_err());
        assert!(parse_node_id_hex("abcd").is_err());
    }

    #[test]
    fn key_persists_across_loads() {
        let dir = tempfile::tempdir().unwrap();
        let key_file = dir.path().join("node.key");
        let first = load_or_create_secret_key(&key_file).unwrap();
        let second = load_or_create_secret_key(&key_file).unwrap();
        assert_eq!(first.public(), second.public());
    }

    #[test]
    fn missing_parent_directory_is_created() {
        let dir = tempfile::tempdir().unwrap();
        let key_file = dir.path().join("nested/secrets/node.key");
        load_or_create_secret_key(&key_file).unwrap();
        assert!(key_file.exists());
    }

    #[cfg(unix)]
    #[test]
    fn key_file_is_owner_only() {
        use std::os::unix::fs::PermissionsExt;
        let dir = tempfile::tempdir().unwrap();
        let key_file = dir.path().join("node.key");
        load_or_create_secret_key(&key_file).unwrap();
        let mode = std::fs::metadata(&key_file).unwrap().permissions().mode();
        assert_eq!(mode & 0o777, 0o600);
    }

    #[cfg(unix)]
    #[test]
    fn secrets_directory_is_pinned_owner_only() {
        use std::os::unix::fs::PermissionsExt;
        let dir = tempfile::tempdir().unwrap();
        let key_file = dir.path().join("secrets/node.key");
        load_or_create_secret_key(&key_file).unwrap();
        let mode = std::fs::metadata(key_file.parent().unwrap())
            .unwrap()
            .permissions()
            .mode();
        assert_eq!(mode & 0o777, 0o700);
    }

    #[cfg(unix)]
    #[test]
    fn loading_a_world_readable_key_is_refused() {
        use std::os::unix::fs::PermissionsExt;
        let dir = tempfile::tempdir().unwrap();
        let key_file = dir.path().join("node.key");
        load_or_create_secret_key(&key_file).unwrap();
        // Loosen the persisted key, then a reload must refuse to start.
        std::fs::set_permissions(&key_file, std::fs::Permissions::from_mode(0o644)).unwrap();
        let err = load_or_create_secret_key(&key_file).unwrap_err();
        assert!(err.to_string().contains("insecure permissions"));
    }
}
