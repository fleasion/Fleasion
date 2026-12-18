"""Roblox version management: browse, install and pin Player builds, as bootstrappers do."""

from .channels import known_channels, refresh_channels
from .deployment import (
    DEFAULT_CHANNEL,
    ChannelUnavailableError,
    ClientVersion,
    Deployment,
    DeploymentClient,
    DeploymentError,
    Package,
    merge_deployments,
    normalise_channel,
    normalise_version_hash,
)
from .installer import (
    InstallCancelledError,
    InstallError,
    InstallPhase,
    InstallProgress,
    VersionInstaller,
)
from .store import (
    VERSION_MANAGEMENT_SUPPORTED,
    InstalledVersion,
    VersionSource,
    find_installed,
    list_installed_versions,
    managed_player_exe,
    pinned_player_exe,
    register_for_modifications,
    remove_managed_version,
    unregister_for_modifications,
)

__all__ = [
    'DEFAULT_CHANNEL',
    'VERSION_MANAGEMENT_SUPPORTED',
    'ChannelUnavailableError',
    'ClientVersion',
    'Deployment',
    'DeploymentClient',
    'DeploymentError',
    'InstallCancelledError',
    'InstallError',
    'InstallPhase',
    'InstallProgress',
    'InstalledVersion',
    'Package',
    'VersionInstaller',
    'VersionSource',
    'find_installed',
    'known_channels',
    'list_installed_versions',
    'managed_player_exe',
    'merge_deployments',
    'normalise_channel',
    'normalise_version_hash',
    'pinned_player_exe',
    'refresh_channels',
    'register_for_modifications',
    'remove_managed_version',
    'unregister_for_modifications',
]
