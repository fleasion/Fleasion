//! Bounded memory of where scans last validated a connection
//!
//! Only addresses and regions are kept, never secrets or memory contents.

use std::sync::{Mutex, PoisonError};

/// The most recent hints for each of the most recent processes
#[derive(Debug)]
pub(crate) struct HintStore<K, V> {
    max_processes: usize,
    max_hints: usize,
    /// Oldest process first; each process's newest hint first
    entries: Mutex<Vec<(K, Vec<V>)>>,
}

impl<K: Copy + PartialEq, V: Copy + PartialEq> HintStore<K, V> {
    pub const fn new(max_processes: usize, max_hints: usize) -> Self {
        Self {
            max_processes,
            max_hints,
            entries: Mutex::new(Vec::new()),
        }
    }

    /// Put `hint` first for `process`, which becomes the newest process
    pub fn remember(&self, process: K, hint: V) {
        let mut entries = self.entries.lock().unwrap_or_else(PoisonError::into_inner);
        let mut hints = entries
            .iter()
            .position(|(key, _)| *key == process)
            .map(|index| entries.remove(index).1)
            .unwrap_or_default();
        hints.retain(|previous| *previous != hint);
        hints.insert(0, hint);
        hints.truncate(self.max_hints);
        entries.push((process, hints));
        if entries.len() > self.max_processes {
            entries.remove(0);
        }
    }

    /// The hints for `process`, newest first
    pub fn get(&self, process: K) -> Vec<V> {
        let entries = self.entries.lock().unwrap_or_else(PoisonError::into_inner);
        return entries
            .iter()
            .find(|(key, _)| *key == process)
            .map(|(_, hints)| hints.clone())
            .unwrap_or_default();
    }

    /// The processes with hints, oldest first
    #[cfg(test)]
    pub fn processes(&self) -> Vec<K> {
        let entries = self.entries.lock().unwrap_or_else(PoisonError::into_inner);
        return entries.iter().map(|(key, _)| *key).collect();
    }
}
