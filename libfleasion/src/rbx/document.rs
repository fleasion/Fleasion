//! A Roblox document: a tree of instances with properties, plus the file
//! data this does not interpret, kept so a document round-trips

use std::collections::HashMap;
use std::sync::Arc;

use super::shared_strings::SharedStrings;
use super::{Name, Properties, RbxError, Variant};

/// An instance's ID within its document. Binary files store these, and Ref
/// properties point at them
pub type Referent = i32;

/// One instance: its class, properties and place in the tree
#[derive(Clone, Debug, PartialEq)]
pub struct Instance {
    pub class_name: Name,
    referent: Referent,
    pub properties: Properties,
    pub is_service: bool,
    children: Vec<Referent>,
    parent: Option<Referent>,
}

impl Instance {
    pub const fn referent(&self) -> Referent {
        self.referent
    }

    pub fn children(&self) -> &[Referent] {
        &self.children
    }

    pub const fn parent(&self) -> Option<Referent> {
        self.parent
    }
}

/// A property chunk in a format this does not decode, kept as it was read
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct RawProperty {
    pub class_name: String,
    pub name: String,
    pub type_id: u8,
    pub payload: Vec<u8>,
    pub owners: RawOwners,
}

/// The instances a [`RawProperty`]'s payload holds values for, in the order
/// it holds them. The payload can't be taken apart, so it is only written
/// while these are all the instances of its class
#[derive(Clone, Debug, PartialEq, Eq)]
pub enum RawOwners {
    /// Instances of the document that was read
    Instances(Arc<[Referent]>),
    /// Places among the class's instances, breadth first, for a payload
    /// copied from another document with the same tree
    Places(Arc<[usize]>),
}

/// A chunk of a kind this does not know, kept decompressed
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct RawChunk {
    pub name: [u8; 4],
    pub data: Vec<u8>,
}

/// A tree of instances. Instances keep the order they were added in, and
/// each one's children keep theirs. A binary model's roots are in the order
/// the file lists them as children of nothing
///
/// A new instance never gets the referent of one removed before, so a Ref
/// left pointing at a removed instance stays dangling rather than pointing
/// at the new one.
#[derive(Clone, Debug, Default)]
pub struct Document {
    instances: HashMap<Referent, Instance>,
    order: Vec<Referent>,
    /// The highest referent any instance has had, removed ones included
    highest: Option<Referent>,
    pub metadata: Vec<(String, String)>,
    pub raw_properties: Vec<RawProperty>,
    pub raw_chunks: Vec<RawChunk>,
}

/// Documents are equal when their contents are, whatever referents they handed out before
impl PartialEq for Document {
    fn eq(&self, other: &Self) -> bool {
        self.instances == other.instances
            && self.order == other.order
            && self.metadata == other.metadata
            && self.raw_properties == other.raw_properties
            && self.raw_chunks == other.raw_chunks
    }
}

impl Document {
    pub fn new() -> Self {
        Self::default()
    }

    pub fn len(&self) -> usize {
        self.order.len()
    }

    pub fn is_empty(&self) -> bool {
        self.order.is_empty()
    }

    pub fn get(&self, referent: Referent) -> Option<&Instance> {
        self.instances.get(&referent)
    }

    pub fn get_mut(&mut self, referent: Referent) -> Option<&mut Instance> {
        self.instances.get_mut(&referent)
    }

    /// Every instance, in the order they were added
    pub fn instances(&self) -> impl Iterator<Item = &Instance> {
        self.order.iter().map(|referent| &self.instances[referent])
    }

    /// The instances without a parent, in the order they were added
    pub fn roots(&self) -> impl Iterator<Item = &Instance> {
        self.instances()
            .filter(|instance| instance.parent.is_none())
    }

    /// Whether the document is a place rather than a model: whether it holds
    /// a service or a DataModel, as [`crate::asset::classify`] tells from a
    /// file
    pub fn is_place(&self) -> bool {
        self.instances().any(|instance| {
            instance.is_service || super::PLACE_CLASSES.contains(&instance.class_name.as_str())
        })
    }

    /// The distinct shared strings the instances' properties hold, in order
    /// of first use
    pub fn shared_strings(&self) -> Vec<&[u8]> {
        let mut shared = SharedStrings::default();
        for instance in self.instances() {
            for value in instance.properties.values() {
                if let Variant::SharedString(bytes) = value {
                    shared.add(bytes);
                }
            }
        }
        return shared.strings;
    }

    /// Every instance, breadth first from the roots
    pub fn breadth_first(&self) -> Vec<Referent> {
        let mut found: Vec<Referent> = self.roots().map(Instance::referent).collect();
        self.extend_with_descendants(&mut found);
        return found;
    }

    /// An instance and all its descendants, breadth first
    pub fn descendants(&self, referent: Referent) -> Vec<Referent> {
        let mut found = Vec::new();
        if self.instances.contains_key(&referent) {
            found.push(referent);
        }
        self.extend_with_descendants(&mut found);
        return found;
    }

    /// Add the descendants of some instances after them, breadth first
    fn extend_with_descendants(&self, found: &mut Vec<Referent>) {
        let mut index = 0;
        while index < found.len() {
            found.extend_from_slice(&self.instances[&found[index]].children);
            index += 1;
        }
    }

    /// A referent no instance has, after every one handed out before
    fn unused_referent(&self) -> Referent {
        let next = self.highest.map_or(0, |highest| highest.saturating_add(1));
        if !self.instances.contains_key(&next) {
            return next;
        }
        return (0..)
            .find(|candidate| !self.instances.contains_key(candidate))
            .unwrap_or(0);
    }

    /// Add an instance with a new referent, under `parent` or as a root
    pub fn insert(
        &mut self,
        class_name: impl Into<Name>,
        parent: Option<Referent>,
    ) -> Result<Referent, RbxError> {
        let referent = self.unused_referent();
        self.insert_with_referent(class_name, referent, parent)?;
        return Ok(referent);
    }

    /// Add an instance with a given referent, which must be unused
    pub fn insert_with_referent(
        &mut self,
        class_name: impl Into<Name>,
        referent: Referent,
        parent: Option<Referent>,
    ) -> Result<(), RbxError> {
        if self.instances.contains_key(&referent) {
            return Err(RbxError::Invalid(format!(
                "referent {referent} is already used"
            )));
        }
        if let Some(parent) = parent
            && !self.instances.contains_key(&parent)
        {
            return Err(RbxError::Invalid(format!(
                "no instance has referent {parent}"
            )));
        }
        self.instances.insert(
            referent,
            Instance {
                class_name: class_name.into(),
                referent,
                properties: Properties::new(),
                is_service: false,
                children: Vec::new(),
                parent,
            },
        );
        if let Some(parent) = parent
            && let Some(parent) = self.instances.get_mut(&parent)
        {
            parent.children.push(referent);
        }
        self.order.push(referent);
        self.highest = Some(
            self.highest
                .map_or(referent, |highest| highest.max(referent)),
        );
        return Ok(());
    }

    /// Give many instances their parents at once, from pairs of a child and
    /// its parent, in order. The last pair of a child counts, and one that
    /// names a missing instance or would close a loop is skipped
    pub(super) fn set_parents(&mut self, links: &[(Referent, Referent)]) {
        let last: HashMap<Referent, usize> = links
            .iter()
            .enumerate()
            .filter(|(_, (child, parent))| {
                child != parent
                    && self.instances.contains_key(child)
                    && self.instances.contains_key(parent)
            })
            .map(|(index, &(child, _))| (child, index))
            .collect();

        // An ancestor of each instance, nearer the root each time one is
        // looked up. Walking all the way up for each link would take time
        // in proportion to the square of a chain's length
        let mut above: HashMap<Referent, Referent> = HashMap::new();
        for (index, &(child, parent)) in links.iter().enumerate() {
            if last.get(&child) != Some(&index) || self.instances[&child].parent.is_some() {
                continue;
            }

            let mut root = parent;
            while let Some(&higher) = above.get(&root) {
                if let Some(&highest) = above.get(&higher) {
                    above.insert(root, highest);
                }
                root = higher;
            }
            if root == child {
                continue;
            }

            above.insert(child, parent);
            if let Some(instance) = self.instances.get_mut(&child) {
                instance.parent = Some(parent);
            }
            if let Some(instance) = self.instances.get_mut(&parent) {
                instance.children.push(child);
            }
        }
    }

    /// Put the roots in the order `listed` has them, by the last place of
    /// each. Ones it doesn't have come last, in the order they are in
    pub(super) fn order_roots(&mut self, listed: impl Iterator<Item = Referent>) {
        let places: HashMap<Referent, usize> = listed.zip(0..).collect();
        let mut roots: Vec<Referent> = self.roots().map(Instance::referent).collect();
        roots.sort_by_key(|root| places.get(root).copied().unwrap_or(usize::MAX));

        let mut roots = roots.into_iter();
        for referent in &mut self.order {
            if self.instances[referent].parent.is_none()
                && let Some(root) = roots.next()
            {
                *referent = root;
            }
        }
    }

    /// Move an instance under `parent`, after its other children, or make it
    /// a root. An instance cannot be moved under itself or a descendant
    pub fn set_parent(
        &mut self,
        child: Referent,
        parent: Option<Referent>,
    ) -> Result<(), RbxError> {
        if !self.instances.contains_key(&child) {
            return Err(RbxError::Invalid(format!(
                "no instance has referent {child}"
            )));
        }
        if let Some(parent) = parent {
            if !self.instances.contains_key(&parent) {
                return Err(RbxError::Invalid(format!(
                    "no instance has referent {parent}"
                )));
            }
            let mut ancestor = Some(parent);
            while let Some(current) = ancestor {
                if current == child {
                    return Err(RbxError::Invalid(
                        "an instance cannot be parented to itself or a descendant".to_owned(),
                    ));
                }
                ancestor = self.instances[&current].parent;
            }
        }

        if let Some(old) = self.instances[&child].parent
            && let Some(old_parent) = self.instances.get_mut(&old)
        {
            old_parent.children.retain(|&referent| referent != child);
        }
        if let Some(parent) = parent
            && let Some(new_parent) = self.instances.get_mut(&parent)
        {
            new_parent.children.push(child);
        }
        if let Some(instance) = self.instances.get_mut(&child) {
            instance.parent = parent;
        }
        return Ok(());
    }

    /// Remove an instance and its descendants, returning how many went
    pub fn remove(&mut self, referent: Referent) -> usize {
        return self.remove_all([referent]);
    }

    /// Remove several instances and their descendants, returning how many
    /// went. Faster than removing them one by one
    pub fn remove_all(&mut self, referents: impl IntoIterator<Item = Referent>) -> usize {
        let mut count = 0;
        for referent in referents {
            // Detaching first keeps the parent's child list right
            let _ = self.set_parent(referent, None);
            for gone in self.descendants(referent) {
                self.instances.remove(&gone);
                count += 1;
            }
        }
        if count > 0 {
            self.order.retain(|kept| self.instances.contains_key(kept));
        }
        return count;
    }

    /// Copy the chunks and property payloads this does not decode from
    /// another document, as a rebuilt copy of it keeps them
    pub fn copy_unknown_data(&mut self, source: &Self) {
        self.raw_chunks.clone_from(&source.raw_chunks);
        self.raw_properties.clone_from(&source.raw_properties);
        if source.raw_properties.is_empty() {
            return;
        }

        // The copy has referents of its own, so the payloads' instances are
        // told by their places in the tree instead
        let mut counts: HashMap<&str, usize> = HashMap::new();
        let mut places: HashMap<Referent, usize> = HashMap::new();
        for referent in source.breadth_first() {
            let count = counts
                .entry(source.instances[&referent].class_name.as_str())
                .or_default();
            places.insert(referent, *count);
            *count += 1;
        }
        let mut copied: HashMap<*const Referent, Arc<[usize]>> = HashMap::new();
        for raw in &mut self.raw_properties {
            let RawOwners::Instances(owners) = &raw.owners else {
                continue;
            };
            let places = copied.entry(owners.as_ptr()).or_insert_with(|| {
                owners
                    .iter()
                    // A removed instance has no place, so the payload is not written
                    .map(|owner| places.get(owner).copied().unwrap_or(usize::MAX))
                    .collect()
            });
            raw.owners = RawOwners::Places(places.clone());
        }
    }

    /// The value of a metadata entry
    pub fn metadata_value(&self, key: &str) -> Option<&str> {
        self.metadata
            .iter()
            .find(|(name, _)| name == key)
            .map(|(_, value)| value.as_str())
    }

    /// Set a metadata entry, keeping its position if it exists
    pub fn set_metadata(&mut self, key: impl Into<String>, value: impl Into<String>) {
        let key = key.into();
        let value = value.into();
        match self.metadata.iter_mut().find(|(name, _)| *name == key) {
            Some(entry) => entry.1 = value,
            None => self.metadata.push((key, value)),
        }
    }

    /// Set many metadata entries, as [`Self::set_metadata`] sets one
    pub(super) fn extend_metadata(&mut self, entries: impl IntoIterator<Item = (String, String)>) {
        let mut places: HashMap<String, usize> = self
            .metadata
            .iter()
            .enumerate()
            .map(|(index, (key, _))| (key.clone(), index))
            .collect();
        for (key, value) in entries {
            if let Some(&index) = places.get(&key) {
                self.metadata[index].1 = value;
            } else {
                places.insert(key.clone(), self.metadata.len());
                self.metadata.push((key, value));
            }
        }
    }
}
