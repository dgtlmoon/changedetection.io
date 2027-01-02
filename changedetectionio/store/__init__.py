import shutil

from changedetectionio.strtobool import strtobool

from changedetectionio.validate_url import is_safe_valid_url

from flask import (
    flash,
    has_request_context
)
from flask_babel import gettext

from ..model import App, Watch
from copy import deepcopy
from os import path, unlink
import json
import os
import re
import secrets
import sys
import time
import uuid as uuid_builder
from loguru import logger
from blinker import signal

from ..model.Tags import TagsDict

# Faster JSON serialization, stdlib json is used when it is missing.
# meteorjson is the maintained fork of orjson with the same API. Never import the original orjson here
try:
    import meteorjson as orjson

    HAS_ORJSON = True
except ImportError:
    HAS_ORJSON = False

from ..processors import get_custom_watch_obj_for_processor, find_processors, is_plain_processor_name

# Import the base class and helpers
from .file_saving_datastore import (FileSavingDataStore, load_all_watches, load_all_tags, load_watch_from_file,
                                    save_json_atomic)
from .updates import DatastoreUpdatesMixin

# Because the server will run as a daemon and wont know the URL for notification links when firing off a notification
BASE_URL_NOT_SET_TEXT = '("Base URL" not set - see settings - notifications)'

dictfilt = lambda x, y: dict([(i, x[i]) for i in x if i in set(y)])


# Is there an existing library to ensure some data store (JSON etc) is in sync with CRUD methods?
# Open a github issue if you know something :)
# https://stackoverflow.com/questions/6190468/how-to-trigger-function-on-value-change
_TAG_UUID_RE = re.compile(r'^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$', re.IGNORECASE)


class ChangeDetectionStore(DatastoreUpdatesMixin, FileSavingDataStore):
    __version_check = True

    def __init__(self, datastore_path="/datastore", include_default_watches=True, version_tag="0.0.0"):
        # Initialize parent class
        super().__init__()

        # Should only be active for docker
        # logging.basicConfig(filename='/dev/stdout', level=logging.INFO)
        self.datastore_path = datastore_path
        self.start_time = time.time()

        # Named browser configs (browsers.json) - optional, backup-friendly, lazy-loaded.
        # Set here in __init__ so it exists on every path (fresh install included).
        from changedetectionio.model.browser_config import BrowserConfigStore, register_browser_config_store
        self.browser_config_store = BrowserConfigStore(self.datastore_path, self.lock)
        # Share this (lock-bearing, mtime-cached) instance with Watch objects, which only hold
        # the data dict + their path and reach the store via the per-path registry.
        register_browser_config_store(self.datastore_path, self.browser_config_store)

        self.save_version_copy_json_db(version_tag)
        self.reload_state(datastore_path=datastore_path, include_default_watches=include_default_watches, version_tag=version_tag)

    def get_default_backend(self):
        """The global "Default browser" (settings.application.fetch_backend) - the single source
        of truth a watch/group set to 'system' resolves to. Set only on the /settings/browsers tab
        (its per-row radio); the Settings page shows it read-only. May be a built-in engine name
        or a user browser-config id. See Watch.get_fetch_backend for the per-watch resolution."""
        return self.__data['settings']['application'].get('fetch_backend', 'html_requests')

    def save_version_copy_json_db(self, version_tag):
        """
        Create version-tagged backup of changedetection.json.

        This is called on version upgrades to preserve a backup in case
        the new version has issues.
        """
        import re

        version_text = re.sub(r'\D+', '-', version_tag)
        db_path = os.path.join(self.datastore_path, "changedetection.json")
        db_path_version_backup = os.path.join(self.datastore_path, f"changedetection-{version_text}.json")

        if not os.path.isfile(db_path_version_backup) and os.path.isfile(db_path):
            from shutil import copyfile
            logger.info(f"Backing up changedetection.json due to new version to '{db_path_version_backup}'.")
            copyfile(db_path, db_path_version_backup)

    def _load_settings(self, filename="changedetection.json"):
        """
        Load settings from storage.

        File backend implementation: reads from changedetection.json

        Returns:
            dict: Settings data loaded from storage
        """
        changedetection_json = os.path.join(self.datastore_path, filename)

        logger.info(f"Loading settings from {changedetection_json}")

        if HAS_ORJSON:
            with open(changedetection_json, 'rb') as f:
                return orjson.loads(f.read())
        else:
            with open(changedetection_json, 'r', encoding='utf-8') as f:
                return json.load(f)

    def _apply_settings(self, settings_data):
        """
        Apply loaded settings data to internal data structure.

        Args:
            settings_data: Dictionary loaded from changedetection.json
        """
        # Apply top-level fields
        if 'app_guid' in settings_data:
            self.__data['app_guid'] = settings_data['app_guid']
        if 'build_sha' in settings_data:
            self.__data['build_sha'] = settings_data['build_sha']
        if 'version_tag' in settings_data:
            self.__data['version_tag'] = settings_data['version_tag']

        # Apply settings sections
        if 'settings' in settings_data:
            if 'headers' in settings_data['settings']:
                self.__data['settings']['headers'].update(settings_data['settings']['headers'])
            if 'requests' in settings_data['settings']:
                self.__data['settings']['requests'].update(settings_data['settings']['requests'])
            if 'application' in settings_data['settings']:
                self.__data['settings']['application'].update(settings_data['settings']['application'])

                # Use our Tags dict with cleanup helpers etc
                # @todo Same for Watches
                existing_tags = settings_data.get('settings', {}).get('application', {}).get('tags') or {}
                self.__data['settings']['application']['tags'] = TagsDict(existing_tags, datastore_path=self.datastore_path)

        # More or less for the old format which had this data in the one url-watches.json
        # cant hurt to leave it here,
        if 'watching' in settings_data:
            self.__data['watching'].update(settings_data['watching'])

    def _rehydrate_tags(self):
        """Rehydrate tag entities from stored data into Tag objects."""
        from ..model import Tag

        for uuid, tag in self.__data['settings']['application']['tags'].items():
            self.__data['settings']['application']['tags'][uuid] = Tag.model(
                datastore_path=self.datastore_path,
                __datastore=self.__data,
                default=tag
            )
            logger.info(f"Tag: {uuid} {tag['title']}")

    def _rehydrate_watches(self):
        """Rehydrate watch entities from stored data (converts dicts to Watch objects)."""
        watch_count = len(self.__data.get('watching', {}))
        if watch_count == 0:
            return

        logger.info(f"Rehydrating {watch_count} watches...")
        watching_rehydrated = {}
        for uuid, watch_dict in self.__data.get('watching', {}).items():
            if isinstance(watch_dict, Watch.model):
                # _load_watches() already made a Watch of it, only a watch still kept in the settings file (the old format) is a dict
                watching_rehydrated[uuid] = watch_dict
            elif isinstance(watch_dict, dict):
                watching_rehydrated[uuid] = self.rehydrate_entity(uuid, watch_dict)
            else:
                logger.error(f"Watch UUID {uuid} is not a valid watch, skipping")

        self.__data['watching'] = watching_rehydrated
        logger.success(f"Rehydrated {watch_count} watches into Watch objects")


    def _load_state(self, main_settings_filename="changedetection.json"):
        """
        Load complete datastore state from storage.

        Orchestrates loading of settings, watches, and tags using polymorphic methods.
        """
        # Load settings
        settings_data = self._load_settings(filename=main_settings_filename)
        self._apply_settings(settings_data)

        # Load watches, scan them from the disk
        self._load_watches()
        self._rehydrate_watches()

        # Load tags from individual tag.json files
        # These will override any tags in settings (migration path)
        self._load_tags()

        # Rehydrate any remaining tags from settings (legacy/fallback)
        self._rehydrate_tags()

    def reload_state(self, datastore_path, include_default_watches, version_tag):
        """
        Load datastore from storage or create new one.

        Supports two scenarios:
        1. NEW format: changedetection.json exists → load and run updates if needed
        2. EMPTY: No changedetection.json → create new OR trigger migration from legacy

        Note: Legacy url-watches.json migration happens in update_26, not here.
        """
        logger.info(f"Datastore path is '{datastore_path}'")

        # CRITICAL: Update datastore_path (was using old path from __init__)
        self.datastore_path = datastore_path

        # Initialize data structure
        self.__data = App.model(datastore_path=datastore_path)
        self.json_store_path = os.path.join(self.datastore_path, "changedetection.json")

        # Base definition for all watchers (deepcopy part of #569)
        self.generic_definition = deepcopy(Watch.model(datastore_path=datastore_path, __datastore=self.__data, default={}))

        # Load build SHA if available (Docker deployments)
        if path.isfile('changedetectionio/source.txt'):
            with open('changedetectionio/source.txt') as f:
                self.__data['build_sha'] = f.read()

        # Check if datastore already exists
        changedetection_json = os.path.join(self.datastore_path, "changedetection.json")
        changedetection_json_old_schema = os.path.join(self.datastore_path, "url-watches.json")

        if os.path.exists(changedetection_json):
            # Run schema updates if needed
            # Pass current schema version from loaded datastore (defaults to 0 if not set)
            # Load existing datastore (changedetection.json + watch.json files)
            logger.info("Loading existing datastore")
            self._load_state()
            current_schema = self.data['settings']['application'].get('schema_version', 0)
            self.run_updates(current_schema_version=current_schema)

        # Legacy datastore detected - trigger migration, even works if the schema is much before the migration step.
        elif os.path.exists(changedetection_json_old_schema):

            logger.critical(f"Legacy datastore detected at {changedetection_json_old_schema}, loading and running updates")
            self._load_state(main_settings_filename="url-watches.json")
            # update 26 will load the whole old config from disk to __data
            current_schema = self.__data['settings']['application'].get('schema_version', 0)
            self.run_updates(current_schema_version=current_schema)
            # Probably tags were also shifted to disk and many other changes, so best to reload here.
            self._load_state()

        else:
            # No datastore yet - check if this is a fresh install or legacy migration
            self.init_fresh_install(include_default_watches=include_default_watches,
                                    version_tag=version_tag)
            # Maybe they copied a bunch of watch subdirs across too
            self._load_state()

        # Runs for every datastore - new, existing or migrated. These used to run on every startup, until the
        # move to per-watch files put them inside init_fresh_install(), where they only ran for brand-new
        # installs (so e.g. removepassword.lock did nothing).
        self._after_load(version_tag)

    def _after_load(self, version_tag):
        # The groups are loaded after the watches, and one can decide the processor of its watches
        self.recast_watches_for_processor_in_use()
        """Startup housekeeping once the datastore is loaded: the running version, missing IDs and tokens,
        and the password reset lockfile."""
        # Set version tag
        self.__data['version_tag'] = version_tag

        # Validate proxies.json if it exists
        _ = self.proxy_list  # Just to test parsing

        # Ensure app_guid exists (for datastores loaded from existing files)
        if 'app_guid' not in self.__data:
            if "pytest" in sys.modules or "PYTEST_CURRENT_TEST" in os.environ:
                self.__data['app_guid'] = "test-" + str(uuid_builder.uuid4())
            else:
                self.__data['app_guid'] = str(uuid_builder.uuid4())
            self.commit()

        # Ensure RSS access token exists
        if not self.__data['settings']['application'].get('rss_access_token'):
            secret = secrets.token_hex(16)
            self.__data['settings']['application']['rss_access_token'] = secret
            self.commit()

        # Ensure API access token exists
        if not self.__data['settings']['application'].get('api_access_token'):
            secret = secrets.token_hex(16)
            self.__data['settings']['application']['api_access_token'] = secret
            self.commit()

        # Handle password reset lockfile
        password_reset_lockfile = os.path.join(self.datastore_path, "removepassword.lock")
        if path.isfile(password_reset_lockfile):
            self.remove_password()
            unlink(password_reset_lockfile)


    def init_fresh_install(self, include_default_watches, version_tag):
      # Generate app_guid FIRST (required for all operations)
        if "pytest" in sys.modules or "PYTEST_CURRENT_TEST" in os.environ:
            self.__data['app_guid'] = "test-" + str(uuid_builder.uuid4())
        else:
            self.__data['app_guid'] = str(uuid_builder.uuid4())

        # Generate RSS access token
        self.__data['settings']['application']['rss_access_token'] = secrets.token_hex(16)

        # Generate API access token
        self.__data['settings']['application']['api_access_token'] = secrets.token_hex(16)

        logger.warning(f"No datastore found, creating new datastore at {self.datastore_path}")

        # Set schema version to latest (no updates needed)
        latest_update_available = self.get_updates_available().pop()
        logger.info(f"Marking fresh install to schema version {latest_update_available}")
        self.__data['settings']['application']['schema_version'] = latest_update_available

        # Add default watches if requested
        if include_default_watches:
            self.add_watch(
                url='https://news.ycombinator.com/',
                tag='Tech news',
                extras={'fetch_backend': 'html_requests'}
            )
            self.add_watch(
                url='https://changedetection.io/CHANGELOG.txt',
                tag='changedetection.io',
                extras={'fetch_backend': 'html_requests'}
            )

        # Create changedetection.json immediately
        try:
            self._save_settings()
            logger.info("Created changedetection.json for new datastore")
        except Exception as e:
            logger.error(f"Failed to create initial changedetection.json: {e}")



    def rehydrate_entity(self, uuid, entity, processor_override=None):
        """Set the dict back to the dict Watch object"""
        entity['uuid'] = uuid

        if processor_override:
            entity['processor'] = processor_override

        # A watch.json from a restored backup or edited on disk can hold anything here, and the name is
        # used in filenames. Only its shape is checked: a plugin processor that is not installed right now
        # keeps its name (and with it its history).
        processor = entity.get('processor')
        if processor is not None and not is_plain_processor_name(processor):
            logger.warning(f"Watch {uuid} has a processor name that is not a plain name {processor!r}, using 'text_json_diff'")
            entity['processor'] = 'text_json_diff'

        watch_class = get_custom_watch_obj_for_processor(entity.get('processor'))

        if entity.get('processor') != 'text_json_diff':
            logger.trace(f"Loading Watch object '{watch_class.__module__}.{watch_class.__name__}' for UUID {uuid}")

        entity = watch_class(datastore_path=self.datastore_path, __datastore=self.__data, default=entity)
        return entity

    # ============================================================================
    # FileSavingDataStore Abstract Method Implementations
    # ============================================================================

    def _watch_exists(self, uuid):
        """Check if watch exists in datastore."""
        return uuid in self.__data['watching']

    def _get_watch_dict(self, uuid):
        """Get watch as dictionary."""
        return dict(self.__data['watching'][uuid])

    def _build_settings_data(self):
        """
        Build settings data structure for saving.

        Tags behavior depends on schema version:
        - Before update_28 (schema < 28): Tags saved in settings for migration
        - After update_28 (schema >= 28): Tags excluded from settings (in individual files)

        Returns:
            dict: Settings data ready for serialization
        """
        import copy

        # Deep copy settings to avoid modifying the original
        settings_copy = copy.deepcopy(self.__data['settings'])

        # Is saved as {uuid}/tag.json
        settings_copy['application']['tags'] = {}

        return {
            'note': 'Settings file - watches are in {uuid}/watch.json, tags are in {uuid}/tag.json',
            'app_guid': self.__data.get('app_guid'),
            'settings': settings_copy,
            'build_sha': self.__data.get('build_sha'),
            'version_tag': self.__data.get('version_tag')
        }

    def _save_settings(self):
        """
        Save settings to storage.

        File backend implementation: saves to changedetection.json
        Implementation of abstract method from FileSavingDataStore.
        Uses the generic save_json_atomic helper.

        Raises:
            OSError: If disk is full or other I/O error
        """
        settings_data = self._build_settings_data()
        changedetection_json = os.path.join(self.datastore_path, "changedetection.json")
        save_json_atomic(changedetection_json, settings_data, label="settings")

    def _load_watches(self):
        """
        Load all watches from storage.

        File backend implementation: reads individual watch.json files
        Implementation of abstract method from FileSavingDataStore.
        Delegates to helper function and stores results in internal data structure.
        """

        # Store loaded data
        # @note this will also work for the old legacy format because self.__data['watching'] should already have them loaded by this point.
        self.__data['watching'].update(load_all_watches(
            self.datastore_path,
            self.rehydrate_entity
        ))
        logger.debug(f"Loaded {len(self.__data['watching'])} watches")

    def _load_tags(self):
        """
        Load all tags from storage.

        File backend implementation: reads individual tag.json files.
        Tags loaded from files override any tags in settings (migration path).
        """
        from ..model import Tag

        def rehydrate_tag(uuid, entity_dict):
            """Rehydrate tag as Tag object."""
            entity_dict['uuid'] = uuid

            return Tag.model(
                datastore_path=self.datastore_path,
                __datastore=self.__data,
                default=entity_dict
            )

        tags = load_all_tags(
            self.datastore_path,
            rehydrate_tag
        )

        # Override settings tags with loaded tags
        # This ensures tag.json files take precedence over settings
        if tags:
            self.__data['settings']['application']['tags'].update(tags)
            logger.info(f"Loaded {len(tags)} tags from individual tag.json files")

    def _delete_watch(self, uuid):
        """
        Delete a watch from storage.

        File backend implementation: deletes entire {uuid}/ directory recursively.
        Implementation of abstract method from FileSavingDataStore.

        Args:
            uuid: Watch UUID to delete
        """
        watch_dir = os.path.join(self.datastore_path, uuid)
        if os.path.exists(watch_dir):
            shutil.rmtree(watch_dir)
            logger.info(f"Deleted watch directory: {watch_dir}")

    # ============================================================================
    # Watch Management Methods
    # ============================================================================

    def set_last_viewed(self, uuid, timestamp, send_signal=True):
        logger.debug(f"Setting watch UUID: {uuid} last viewed to {int(timestamp)}")
        self.data['watching'][uuid].update({'last_viewed': int(timestamp)})
        self.data['watching'][uuid].commit()

        # Bulk callers (mark-all-viewed) pass send_signal=False and emit one summary event
        # afterwards instead. Each signal fans out to handle_watch_update(), which rescans
        # EVERY watch twice (errored_count + unread_changes_count), takes the queue and
        # worker-pool locks, and broadcasts 3 socket events — so signalling per watch makes
        # a bulk mark O(n^2) with 3n emits, and floods every connected browser with n
        # row updates it will immediately re-render anyway.
        if send_signal:
            watch_check_update = signal('watch_check_update')
            if watch_check_update:
                watch_check_update.send(watch_uuid=uuid)

    def remove_password(self):
        self.__data['settings']['application']['password'] = False
        self.commit()

    def clear_all_last_checksums(self):
        """
        Delete all last-checksum.txt files to force reprocessing of all watches.

        This should be called when global settings change, since watches inherit
        configuration and need to reprocess even if their individual watch dict
        hasn't been modified.

        Note: We delete the checksum file rather than setting was_edited=True because:
        - was_edited is not persisted across restarts
        - File deletion ensures reprocessing works across app restarts
        """
        deleted_count = 0
        for uuid in self.__data['watching'].keys():
            watch = self.__data['watching'][uuid]
            if watch.data_dir:
                checksum_file = os.path.join(watch.data_dir, 'last-checksum.txt')
                if os.path.isfile(checksum_file):
                    try:
                        os.remove(checksum_file)
                        deleted_count += 1
                        logger.debug(f"Cleared checksum for watch {uuid}")
                    except OSError as e:
                        logger.warning(f"Failed to delete checksum file for {uuid}: {e}")

        logger.info(f"Cleared {deleted_count} checksum files to force reprocessing")
        return deleted_count

    def recast_watch_for_processor_in_use(self, uuid):
        """The watch, as an object of the Watch class that its processor has (restock_diff adds {{ restock.price }} and
        so on). Which processor that is can change without the watch being saved, when a group decides it."""
        watch = self.__data['watching'].get(uuid)
        if not watch:
            return watch
        watch_class = get_custom_watch_obj_for_processor(watch.processor_in_use)
        if type(watch) is not watch_class:
            logger.debug(f"Watch {uuid} uses processor '{watch.processor_in_use}', making it a {watch_class.__module__}.{watch_class.__name__}")
            # Of a copy and with the lock of update_watch(): a check can be writing to the watch right now
            with self.lock:
                if uuid not in self.__data['watching']:
                    return None
                watch = watch_class(datastore_path=self.datastore_path, __datastore=self.__data, default=dict(self.__data['watching'][uuid]))
                self.__data['watching'][uuid] = watch
        return watch

    def recast_watches_for_processor_in_use(self):
        from changedetectionio.listing_scope import one_listing
        with one_listing():
            for uuid in list(self.__data['watching'].keys()):
                self.recast_watch_for_processor_in_use(uuid)

    def group_was_changed(self, tag_uuid):
        """After the settings of a group were saved (its page, the API). Returns how many checksums were cleared."""
        self.recast_watches_for_processor_in_use()
        return self.clear_checksums_for_tag(tag_uuid)

    def clear_checksums_for_tag(self, tag_uuid):
        """
        Delete last-checksum.txt files for all watches using a specific tag.

        This should be called when a tag configuration is edited, since watches
        inherit tag settings and need to reprocess.

        Args:
            tag_uuid: UUID of the tag that was modified

        Returns:
            int: Number of checksum files deleted
        """
        deleted_count = 0
        for uuid, watch in self.__data['watching'].items():
            if watch.get('tags') and tag_uuid in watch['tags']:
                if watch.data_dir:
                    checksum_file = os.path.join(watch.data_dir, 'last-checksum.txt')
                    if os.path.isfile(checksum_file):
                        try:
                            os.remove(checksum_file)
                            deleted_count += 1
                            logger.debug(f"Cleared checksum for watch {uuid} (tag {tag_uuid})")
                        except OSError as e:
                            logger.warning(f"Failed to delete checksum file for {uuid}: {e}")

        logger.info(f"Cleared {deleted_count} checksum files for tag {tag_uuid}")
        return deleted_count

    def commit(self):
        """
        Save settings immediately to disk using atomic write.

        Uses atomic write pattern (temp file + rename) for crash safety.

        Fire-and-forget: Logs errors but does not raise exceptions.
        Settings data remains in memory even if save fails, so next commit will retry.
        """
        try:
            self._save_settings()
            logger.debug("Committed settings")
        except Exception as e:
            logger.error(f"Failed to commit settings: {e}")

    def update_watch(self, uuid, update_obj):

        # It's possible that the watch could be deleted before update
        if not self.__data['watching'].get(uuid):
            return

        with self.lock:

            # In python 3.9 we have the |= dict operator, but that still will lose data on nested structures...
            for dict_key, d in self.generic_definition.items():
                if isinstance(d, dict):
                    if update_obj is not None and dict_key in update_obj:
                        self.__data['watching'][uuid][dict_key].update(update_obj[dict_key])
                        del (update_obj[dict_key])

            # @IMPORTANT-TODO: processors have no storage of their own for what a check found, whatever
            # they return in update_obj is merged straight into the watch here (e.g. watch['restock']).
            # Those keys then leak into the raw API GET dict and fail a GET -> PUT round trip as unknown
            # fields, unless core hardcodes them (SYSTEM_MANAGED_NON_SPEC_FIELDS) - a plugin processor can't.
            # Needs a real per-processor storage convention, planned as its own PR for a new release.
            # The example plugin uses watch['processor_state_{name}'] meanwhile, see
            # example_plugins/processor/wordcounter/processor.py
            self.__data['watching'][uuid].update(update_obj)

        # Immediate save
        self.__data['watching'][uuid].commit()

    @property
    def threshold_seconds(self):
        seconds = 0
        for m, n in Watch.mtable.items():
            x = self.__data['settings']['requests']['time_between_check'].get(m)
            if x:
                seconds += x * n
        return seconds

    @property
    def unread_changes_count(self):
        # (a page asks more than once: the menu, the body's classes, the list)
        from changedetectionio.listing_scope import once_per_listing
        return once_per_listing(('unread_changes_count', id(self)), self._count_unread_changes)

    def _count_unread_changes(self):
        unread_changes_count = 0
        for uuid, watch in self.__data['watching'].items():
            if watch.history_n >= 2 and watch.viewed == False:
                unread_changes_count += 1

        return unread_changes_count

    @property
    def data(self):
        # Re #152, Return env base_url if not overriden
        # Re #148 - Some people have just {{ base_url }} in the body or title, but this may break some notification services
        #           like 'Join', so it's always best to atleast set something obvious so that they are not broken.

        active_base_url = BASE_URL_NOT_SET_TEXT
        if self.__data['settings']['application'].get('base_url'):
            active_base_url = self.__data['settings']['application'].get('base_url')
        elif os.getenv('BASE_URL'):
            active_base_url = os.getenv('BASE_URL')

        # I looked at various ways todo the following, but in the end just copying the dict seemed simplest/most reliable
        # even given the memory tradeoff - if you know a better way.. maybe return d|self.__data.. or something
        d = self.__data
        d['settings']['application']['active_base_url'] = active_base_url.strip('" ')
        return d

    # Delete a single watch by UUID
    def delete(self, uuid):
        """
        Delete a watch by UUID.

        Uses abstracted storage method for backend-agnostic deletion.
        Supports 'all' to delete all watches (mainly for testing).

        Args:
            uuid: Watch UUID to delete, or 'all' to delete all watches
        """
        with self.lock:
            if uuid == 'all':
                # Delete all watches - capture UUIDs first before modifying dict
                all_uuids = list(self.__data['watching'].keys())

                for watch_uuid in all_uuids:
                    # Delete from storage using polymorphic method
                    try:
                        self._delete_watch(watch_uuid)
                    except Exception as e:
                        logger.error(f"Failed to delete watch {watch_uuid} from storage: {e}")

                    # Send delete signal
                    watch_delete_signal = signal('watch_deleted')
                    if watch_delete_signal:
                        watch_delete_signal.send(watch_uuid=watch_uuid)

                # Clear the dict
                self.__data['watching'] = {}

                # Mainly used for testing to allow all items to flush before running next test
                time.sleep(1)

            else:
                # Delete single watch from storage using polymorphic method
                try:
                    self._delete_watch(uuid)
                except Exception as e:
                    logger.error(f"Failed to delete watch {uuid} from storage: {e}")

                # Remove from watching dict
                del self.data['watching'][uuid]

                # Send delete signal
                watch_delete_signal = signal('watch_deleted')
                if watch_delete_signal:
                    watch_delete_signal.send(watch_uuid=uuid)

    # Clone a watch by UUID
    def clone(self, uuid):
        url = self.data['watching'][uuid].get('url')
        # No need to deepcopy here - add_watch() will deepcopy extras anyway (line 569)
        # Just pass a dict copy (with lock for thread safety)
        # NOTE: dict() is shallow copy but safe since add_watch() deepcopies it
        with self.lock:
            extras = dict(self.data['watching'][uuid])
        # None when add_watch() refused it (e.g. PAGE_WATCH_LIMIT), having already flashed why
        return self.add_watch(url=url, extras=extras)

    def url_exists(self, url):

        # Snapshot under the lock: a large API import adds watches from a background
        # thread, and walking the live dict while it grows raises
        # "dictionary changed size during iteration".
        with self.lock:
            watches = list(self.__data['watching'].values())

        url = url.lower()
        for watch in watches:
            if watch['url'].lower() == url:
                return True

        return False

    # Remove a watchs data but keep the entry (URL etc)
    def clear_watch_history(self, uuid):
        self.__data['watching'][uuid].clear_watch()
        self.__data['watching'][uuid].commit()

    @property
    def watch_limit(self):
        """Total watches allowed by PAGE_WATCH_LIMIT, or None when there is no limit.

        None means "unlimited" and is the normal case - the env var being absent, empty or
        unparseable all leave the limit switched off entirely. There is no default.
        """
        limit = os.getenv('PAGE_WATCH_LIMIT')
        if not limit:
            return None
        try:
            return int(limit)
        except ValueError:
            logger.warning(f"Invalid PAGE_WATCH_LIMIT value: {limit}, ignoring limit check")
            return None

    def watch_limit_reached(self):
        """True when the limit is set and leaves no room for another watch.

        add_watch() enforces this on its own, but it can only return None. Callers that can
        report something better - a 429 in the API, one flash instead of one per row in the
        importers - should check this first.
        """
        limit = self.watch_limit
        return limit is not None and len(self.__data['watching']) >= limit

    def watch_limit_message(self):
        """The single wording for a blocked add, so every UI surface says the same thing."""
        return gettext("Watch limit reached ({current}/{limit} watches). Cannot add more watches.").format(
            current=len(self.__data['watching']), limit=self.watch_limit
        )

    def add_watch(self, url, tag='', extras=None, tag_uuids=None, save_immediately=True, seed_data_dir=None):
        """
        seed_data_dir: optional path to an existing directory (already in the watch's
        on-disk format, e.g. last-screenshot.png + elements.deflate) that becomes this
        watch's data_dir via a single rename(). Used to "promote" a temporary add-watch
        snapshot into a real watch without re-fetching. See make_temporary_watch_active_watch().
        """

        if extras is None:
            extras = {}

        # Incase these are copied across, assume it's a reference and deepcopy()
        apply_extras = deepcopy(extras)
        apply_extras['tags'] = [] if not apply_extras.get('tags') else apply_extras.get('tags')

        # Was it a share link? try to fetch the data
        if (url.startswith("https://changedetection.io/share/")):
            import requests

            try:
                r = requests.request(method="GET",
                                     url=url,
                                     # So we know to return the JSON instead of the human-friendly "help" page
                                     headers={'App-Guid': self.__data['app_guid']},
                                     timeout=5.0)  # 5 second timeout to prevent blocking
                res = r.json()

                # List of permissible attributes we accept from the wild internet
                for k in [
                    'body',
                    'browser_steps',
                    'css_filter',
                    'extract_text',
                    'headers',
                    'ignore_text',
                    'include_filters',
                    'method',
                    'paused',
                    'previous_md5',
                    'processor',
                    'subtractive_selectors',
                    'tag',
                    'tags',
                    'text_should_not_be_present',
                    'title',
                    'trigger_text',
                    'url',
                    'use_page_title_in_list',
                    'webdriver_js_execute_code',
                ]:
                    if res.get(k):
                        if k != 'css_filter':
                            apply_extras[k] = res[k]
                        else:
                            # We renamed the field and made it a list
                            apply_extras['include_filters'] = [res['css_filter']]

            except Exception as e:
                logger.error(f"Error fetching metadata for shared watch link {url} {str(e)}")
                flash(gettext("Error fetching metadata for {}").format(url), 'error')
                return False

        if not is_safe_valid_url(url):
            if has_request_context():
                flash(gettext('Watch protocol is not permitted or invalid URL format'), 'error')
            else:
                logger.error(f"add_watch: URL '{url}' is not permitted or invalid, skipping.")
            return None

        # Backstop for PAGE_WATCH_LIMIT - every add path funnels through here, so nothing can
        # get past the limit even if a caller forgets to pre-check watch_limit_reached().
        if self.watch_limit_reached():
            logger.error(f"Watch limit reached: {len(self.__data['watching'])}/{self.watch_limit} watches. Cannot add {url}")
            # The CLI (-u) and the API's background import thread have no request context,
            # where flash() raises instead of reporting anything
            if has_request_context():
                flash(self.watch_limit_message(), 'error')
            return None

        if tag and type(tag) == str:
            # A comma separated string of tag *titles*, created when they don't exist yet.
            # An existing tag's UUID is accepted here too: the API documented this field as taking
            # a UUID for years, and honouring that beats creating a tag *titled* with the UUID.
            existing_tag_uuids = self.__data['settings']['application'].get('tags', {})

            for tag_name in self.group_names_in(tag):

                if _TAG_UUID_RE.match(tag_name):
                    if tag_name in existing_tag_uuids:
                        apply_extras['tags'].append(tag_name)
                        continue
                    # UUID-shaped but no such tag, and no tag literally titled that either -
                    # a stale or foreign ID. Skip it rather than leave behind a group named
                    # after a UUID, which is never what the caller wanted.
                    if not self.tag_uuid_for_title(tag_name):
                        logger.warning(f"Tag '{tag_name}' looks like a UUID but no such tag exists, skipping")
                        continue

                tag_uuid = self.add_tag(tag_name)
                # add_tag() returns False for a title it won't create - never let that into the list,
                # a falsy entry blows up every lookup of watch['tags']
                if tag_uuid:
                    apply_extras['tags'].append(tag_uuid)

        # Or if UUIDs given directly
        if tag_uuids:
            for t in tag_uuids:
                apply_extras['tags'] = list(set(apply_extras['tags'] + [t.strip()]))

        # Make any uuids unique
        if apply_extras.get('tags'):
            apply_extras['tags'] = list(set(apply_extras.get('tags')))

        # Nobody chose one: a plugin may know what suits this URL
        if not apply_extras.get('processor'):
            from changedetectionio.pluggy_interface import processor_for_url
            suggested = processor_for_url(url, self)
            if suggested:
                apply_extras['processor'] = suggested

        # 'processor' reaches here from callers that do NOT enum-validate it the way the API does:
        # /imports/import passes request.values through verbatim, and the share-link path above
        # takes it straight out of remote JSON. It later becomes a config filename
        # (f'{processor}.json'), so an unknown value is both a data-integrity problem and how
        # GHSA-mh42-m7cg-49fr escaped the watch directory. Drop it rather than store it; the
        # write paths are contained too, this stops it being persisted at all.
        if apply_extras.get('processor'):
            known_processors = [name for _module, name in find_processors()]
            if apply_extras['processor'] not in known_processors:
                logger.error(f"Ignoring unknown processor {apply_extras['processor']!r} when adding "
                             f"'{url}' - falling back to the default. Known: {known_processors}")
                del apply_extras['processor']

        # If the processor also has its own Watch implementation
        watch_class = get_custom_watch_obj_for_processor(apply_extras.get('processor'))
        new_watch = watch_class(datastore_path=self.datastore_path, __datastore=self.__data, url=url)

        new_uuid = new_watch.get('uuid')

        logger.debug(f"Adding URL '{url}' - {new_uuid}")

        for k in ['uuid', 'history', 'last_checked', 'last_changed', 'newest_history_key', 'previous_md5', 'viewed',
                  'last_checked_processor', 'previous_md5_by_processor']:
            if k in apply_extras:
                del apply_extras[k]

        if not apply_extras.get('date_created'):
            apply_extras['date_created'] = int(time.time())

        new_watch.update(apply_extras)

        # Import, share-link and API callers can hand over "don't use the default" with no interval of its own
        new_watch.ensure_valid_time_between_check()

        # Promote a pre-seeded directory into this watch's data_dir via a single rename()
        # (cheap: same filesystem, no copy). The seed must already be in final on-disk format.
        if seed_data_dir and os.path.isdir(seed_data_dir):
            target_dir = os.path.join(self.datastore_path, new_uuid)
            try:
                shutil.move(seed_data_dir, target_dir)
                logger.debug(f"Seeded watch {new_uuid} data_dir from {seed_data_dir}")
            except Exception as e:
                logger.error(f"Could not seed watch {new_uuid} from {seed_data_dir}: {e}")

        new_watch.ensure_data_dir_exists()
        with self.lock:
            self.__data['watching'][new_uuid] = new_watch

        if save_immediately:
            # Save immediately using commit
            new_watch.commit()
            logger.debug(f"Saved new watch {new_uuid}")

        logger.debug(f"Added '{url}'")

        return new_uuid

    # Where add-watch-ui parks freshly-fetched (but not-yet-saved) snapshots.
    TEMPORARY_WATCH_DIR = "temporary"

    def get_temporary_watch_dir(self, temp_uuid):
        """Resolve datastore_path/temporary/{temp_uuid}, rejecting anything that would
        escape the temporary/ directory (the temp_uuid arrives from a client POST field)."""
        if not temp_uuid or not re.match(r'^[0-9a-fA-F-]{36}$', str(temp_uuid)):
            return None
        base = os.path.realpath(os.path.join(self.datastore_path, self.TEMPORARY_WATCH_DIR))
        target = os.path.realpath(os.path.join(base, str(temp_uuid)))
        if os.path.dirname(target) != base:
            logger.warning(f"Rejected temporary watch path outside {base}: {temp_uuid}")
            return None
        return target

    def make_temporary_watch_active_watch(self, temp_uuid, url, tag='', extras=None):
        """Promote a temporary add-watch snapshot into a real watch.

        The snapshot directory (datastore_path/temporary/{temp_uuid}, already holding
        last-screenshot.png + elements.deflate in final on-disk format) is renamed into
        place as the new watch's data_dir - no re-fetch, no copy. If the temp_uuid is
        missing/expired/invalid we fall back to a normal add_watch() so the UI still works.

        Settings the snapshot recorded for itself in its own watch.json (currently just
        fetch_backend - the browser that rendered the preview) win over the posted form,
        because they describe what actually fetched. add_watch() -> commit() rewrites that
        file in full once the directory has been promoted.
        """
        seed_dir = self.get_temporary_watch_dir(temp_uuid)
        if not (seed_dir and os.path.isdir(seed_dir)):
            seed_dir = None

        extras = dict(extras or {})
        seed_watch_json = os.path.join(seed_dir, "watch.json") if seed_dir else None
        # isfile() first - a snapshot parked before this file existed is normal, not an error
        if seed_watch_json and os.path.isfile(seed_watch_json):
            seed_watch = load_watch_from_file(seed_watch_json, temp_uuid, self.rehydrate_entity)
            if seed_watch and seed_watch.get('fetch_backend'):
                extras['fetch_backend'] = seed_watch.get('fetch_backend')
                logger.debug(f"Promoting temporary watch {temp_uuid} with its recorded "
                             f"fetch_backend '{extras['fetch_backend']}'")

        return self.add_watch(url=url, tag=tag, extras=extras, seed_data_dir=seed_dir)

    def cleanup_temporary_watches(self, ttl_seconds=3600):
        """Remove orphaned snapshot dirs (user clicked Go but never submitted)."""
        base = os.path.join(self.datastore_path, self.TEMPORARY_WATCH_DIR)
        if not os.path.isdir(base):
            return
        now = time.time()
        for name in os.listdir(base):
            d = os.path.join(base, name)
            try:
                if os.path.isdir(d) and (now - os.path.getmtime(d)) > ttl_seconds:
                    shutil.rmtree(d, ignore_errors=True)
                    logger.debug(f"Cleaned orphaned temporary watch {name}")
            except Exception as e:
                logger.error(f"Failed cleaning temporary watch {d}: {e}")

    def _watch_resource_exists(self, watch_uuid, resource_name):
        """
        Check if a watch-related resource exists.

        File backend implementation: checks if file exists in watch directory.

        Args:
            watch_uuid: Watch UUID
            resource_name: Name of resource (e.g., "last-screenshot.png")

        Returns:
            bool: True if resource exists
        """
        resource_path = os.path.join(self.datastore_path, watch_uuid, resource_name)
        return path.isfile(resource_path)

    def visualselector_data_is_ready(self, watch_uuid):
        """
        Check if visual selector data (screenshot + elements) is ready.

        Returns:
            bool: True if both screenshot and elements data exist
        """
        has_screenshot = self._watch_resource_exists(watch_uuid, "last-screenshot.png")
        has_elements = self._watch_resource_exists(watch_uuid, "elements.deflate")
        return has_screenshot and has_elements

    # Old sync_to_json and save_datastore methods removed - now handled by FileSavingDataStore parent class

    @property
    def proxy_list(self):
        # (asked for every watch that a list shows, see listing_scope)
        from changedetectionio.listing_scope import once_per_listing
        return once_per_listing(('proxy_list', id(self)), self._read_proxy_list)

    def _read_proxy_list(self):
        proxy_list = {}
        proxy_list_file = os.path.join(self.datastore_path, 'proxies.json')

        # Load from external config file
        if path.isfile(proxy_list_file):
            if HAS_ORJSON:
                # orjson.loads() expects UTF-8 encoded bytes #3611
                with open(os.path.join(self.datastore_path, "proxies.json"), 'rb') as f:
                    proxy_list = orjson.loads(f.read())
            else:
                with open(os.path.join(self.datastore_path, "proxies.json"), encoding='utf-8') as f:
                    proxy_list = json.load(f)

        # Mapping from UI config if available
        extras = self.data['settings']['requests'].get('extra_proxies')
        if extras:
            i = 0
            for proxy in extras:
                i += 0
                if proxy.get('proxy_name') and proxy.get('proxy_url'):
                    k = "ui-" + str(i) + proxy.get('proxy_name')
                    # from_settings: typed in by a user of the app, unlike the operator's proxies.json above,
                    # so the private address limit is for these (validate_url.is_settings_proxy_url_allowed())
                    proxy_list[k] = {'label': proxy.get('proxy_name'), 'url': proxy.get('proxy_url'), 'from_settings': True}

        if proxy_list and strtobool(os.getenv('ENABLE_NO_PROXY_OPTION', 'True')):
            proxy_list["no-proxy"] = {'label': gettext("No proxy"), 'url': ''}

        return proxy_list if len(proxy_list) else None

    def get_preferred_proxy_for_watch(self, uuid):
        """
        Returns the preferred proxy by ID key
        :param uuid: UUID
        :return: proxy "key" id
        """

        if self.proxy_list is None:
            return None

        # If it's a valid one
        watch = self.data['watching'].get(uuid)

        # The watch's own, or what its groups / a plugin decide for it. Only ever a proxy that exists or "no-proxy".
        from changedetectionio.pluggy_interface import resolve_fetch_route
        chosen_proxy = resolve_fetch_route(watch, self)['proxy']

        if chosen_proxy == "no-proxy":
            return None

        # not valid (including None), try the system one
        return chosen_proxy or self.get_system_proxy()

    def get_system_proxy(self):
        """ID key of the proxy for everything that has not chosen one, None when there are no proxies"""
        if not self.proxy_list:
            return None

        system_proxy_id = self.data['settings']['requests'].get('proxy')
        # Is not None and exists
        if self.proxy_list.get(system_proxy_id):
            return system_proxy_id

        # Fallback - Did not resolve anything, or doesnt exist, use the first available
        return list(self.proxy_list)[0]

    @property
    def has_extra_headers_file(self):
        filepath = os.path.join(self.datastore_path, 'headers.txt')
        return os.path.isfile(filepath)

    def get_all_base_headers(self):
        headers = {}
        # Global app settings
        headers.update(self.data['settings'].get('headers', {}))

        return headers

    def get_all_headers_in_textfile_for_watch(self, uuid):
        from ..model.App import parse_headers_from_text_file
        headers = {}

        # Global in /datastore/headers.txt
        filepath = os.path.join(self.datastore_path, 'headers.txt')
        try:
            if os.path.isfile(filepath):
                headers.update(parse_headers_from_text_file(filepath))
        except Exception as e:
            logger.error(f"ERROR reading headers.txt at {filepath} {str(e)}")

        watch = self.data['watching'].get(uuid)
        if watch:

            # In /datastore/xyz-xyz/headers.txt
            filepath = os.path.join(watch.data_dir, 'headers.txt')
            try:
                if os.path.isfile(filepath):
                    headers.update(parse_headers_from_text_file(filepath))
            except Exception as e:
                logger.error(f"ERROR reading headers.txt at {filepath} {str(e)}")

            # In /datastore/tag-name.txt
            tags = self.get_all_tags_for_watch(uuid=uuid)
            for tag_uuid, tag in tags.items():
                fname = "headers-" + re.sub(r'[\W_]', '', tag.get('title')).lower().strip() + ".txt"
                filepath = os.path.join(self.datastore_path, fname)
                try:
                    if os.path.isfile(filepath):
                        headers.update(parse_headers_from_text_file(filepath))
                except Exception as e:
                    logger.error(f"ERROR reading headers.txt at {filepath} {str(e)}")

        return headers

    def get_tag_overrides_for_watch(self, uuid, attr):
        tags = self.get_all_tags_for_watch(uuid=uuid)
        ret = []

        if tags:
            for tag_uuid, tag in tags.items():
                if attr in tag and tag[attr]:
                    ret = [*ret, *tag[attr]]

        return ret

    def group_names_in(self, text):
        """The group names in a comma separated text, see model.Tag.split_group_names()"""
        from ..model.Tag import split_group_names
        titles = [tag.get('title', '') for tag in self.__data['settings']['application'].get('tags', {}).values()]
        return split_group_names(text, existing_titles=titles)

    def existing_tag_uuids_in(self, text):
        """UUIDs of the groups in a comma separated text of titles (or UUIDs) that exist. Creates nothing."""
        tags = self.__data['settings']['application'].get('tags', {})
        found = [name if name in tags else self.tag_uuid_for_title(name) for name in self.group_names_in(text)]
        return [uuid for uuid in found if uuid]

    def tag_uuid_for_title(self, title):
        """UUID of the tag with this title (case/space insensitive), or None. Creates nothing."""
        n = title.strip().lower()
        if not n:
            return None

        for uuid, tag in self.__data['settings']['application'].get('tags', {}).items():
            if n == tag.get('title', '').lower().strip():
                return uuid

        return None

    def group_title_problem(self, title, uuid=None):
        """Why `title` cannot be the name of the group `uuid`: 'empty', 'exists' (another group has it, in any
        capitals) or None when it can. The one rule for renaming a group, whichever way it is renamed (its edit
        page, the API, MCP): what finds a group by its name (tag_uuid_for_title(), ?tag=, the import's group
        column..) takes the first one with that name, so a second one could not be reached by it any more.

        The name it already has is always fine, so a group that got a name like that before this was checked can
        still have its other settings saved."""
        n = (title or '').strip().lower()
        tag = self.__data['settings']['application'].get('tags', {}).get(uuid) if uuid else None
        if tag is not None and n == (tag.get('title') or '').strip().lower():
            return None
        if not n:
            return 'empty'
        for other_uuid, other in self.__data['settings']['application'].get('tags', {}).items():
            if other_uuid != uuid and n == (other.get('title') or '').strip().lower():
                return 'exists'
        return None

    def add_tag(self, title):
        # If name exists, return that
        n = title.strip().lower()
        logger.debug(f">>> Adding new tag - '{n}'")
        if not n:
            return False

        existing_uuid = self.tag_uuid_for_title(title)
        if existing_uuid:
            logger.warning(f"Tag '{title}' already exists, skipping creation.")
            return existing_uuid

        # Eventually almost everything todo with a watch will apply as a Tag
        # So we use the same model as a Watch
        with self.lock:
            from ..model import Tag
            new_tag = Tag.model(
                datastore_path=self.datastore_path,
                __datastore=self.__data,
                default={
                    'title': title.strip(),
                    'date_created': int(time.time())
                }
            )

            new_uuid = new_tag.get('uuid')

            self.__data['settings']['application']['tags'][new_uuid] = new_tag

        # Save tag to its own tag.json file instead of settings
        new_tag.commit()
        return new_uuid

    def get_all_tags_for_watch(self, uuid):
        """This should be in Watch model but Watch doesn't have access to datastore, not sure how to solve that yet"""
        watch = self.__data['watching'].get(uuid)
        if not watch:
            return {}

        # Start with manually assigned tags, in the order the groups are kept in
        all_tags = self.__data['settings']['application']['tags']
        own = watch.get('tags', [])
        if not own:
            result = {}
        elif len(own) == 1:
            result = {own[0]: all_tags[own[0]]} if own[0] in all_tags else {}
        else:
            own = set(own)
            result = {tag_uuid: tag for tag_uuid, tag in all_tags.items() if tag_uuid in own}

        # Additionally include any tag whose url_match_pattern matches this watch's URL
        watch_url = watch.get('url', '')
        if watch_url:
            # Only the groups that have a pattern are asked, and their patterns are prepared once for a whole list
            # of watches: most groups have none, and a list asks this for every watch it has (see listing_scope)
            from changedetectionio.listing_scope import once_per_listing
            with_url_pattern = once_per_listing(('groups_with_url_pattern', id(self)), self._groups_with_url_pattern)
            if with_url_pattern:
                watch_url = watch_url.lower()
                for tag_uuid, tag, matches in with_url_pattern:
                    if tag_uuid not in result and matches(watch_url):
                        result[tag_uuid] = tag

        return result

    def _groups_with_url_pattern(self):
        """[(uuid, group, Tag.url_matcher())] of the groups that also apply to a watch by its URL"""
        found = []
        for tag_uuid, tag in self.__data['settings']['application']['tags'].items():
            matches = tag.url_matcher()
            if matches:
                found.append((tag_uuid, tag, matches))
        return found

    def tag_exists_by_name(self, tag_name):
        # Check if any tag dictionary has a 'title' attribute matching the provided tag_name
        tags = self.__data['settings']['application']['tags'].values()
        return next((v for v in tags if v.get('title', '').lower() == tag_name.lower()),
                    None)

    def any_watches_have_processor_by_name(self, processor_name):
        for watch in self.data['watching'].values():
            if watch.processor_in_use == processor_name:
                return True
        return False

    def search_watches_for_url(self, query, tag_limit=None, partial=False):
        """Search watches by URL, title, or error messages

        Args:
            query (str): Search term to match against watch URLs, titles, and error messages
            tag_limit (str, optional): Optional tag name to limit search results
            partial: (bool, optional): sub-string matching

        Returns:
            list: List of UUIDs of watches that match the search criteria
        """
        matching_uuids = []
        query = query.lower().strip()
        tag = self.tag_exists_by_name(tag_limit) if tag_limit else False
        # A tag name that matches no tag cannot match any watch, so the filter yields no
        # results. Without this the loop below calls .get() on None and answers with a 500.
        if tag_limit and not tag:
            return []

        for uuid, watch in self.data['watching'].items():
            # Filter by tag if requested
            if tag_limit:
                if not tag.get('uuid') in watch.get('tags', []):
                    continue

            # Search in URL, title, or error messages
            if partial:
                if ((watch.get('title') and query in watch.get('title').lower()) or
                        query in watch.get('url', '').lower() or
                        (watch.get('last_error') and query in watch.get('last_error').lower())):
                    matching_uuids.append(uuid)
            else:
                if ((watch.get('title') and query == watch.get('title').lower()) or
                        query == watch.get('url', '').lower() or
                        (watch.get('last_error') and query == watch.get('last_error').lower())):
                    matching_uuids.append(uuid)

        return matching_uuids

    def get_unique_notification_tokens_available(self):
        # Ask each type of watch if they have any extra notification token to add to the validation
        extra_notification_tokens = {}
        watch_processors_checked = set()

        for watch_uuid, watch in self.__data['watching'].items():
            processor = watch.processor_in_use
            if processor not in watch_processors_checked:
                extra_notification_tokens.update(watch.extra_notification_token_values())
                watch_processors_checked.add(processor)

        return extra_notification_tokens

    def get_unique_notification_token_placeholders_available(self):
        # The actual description of the tokens, could be combined with get_unique_notification_tokens_available instead of doing this twice
        extra_notification_tokens = []
        watch_processors_checked = set()

        for watch_uuid, watch in self.__data['watching'].items():
            processor = watch.processor_in_use
            if processor not in watch_processors_checked:
                extra_notification_tokens += watch.extra_notification_token_placeholder_info()
                watch_processors_checked.add(processor)

        return extra_notification_tokens

    def add_notification_url(self, notification_url):

        logger.debug(f">>> Adding new notification_url - '{notification_url}'")

        notification_urls = self.data['settings']['application'].get('notification_urls', [])

        if notification_url in notification_urls:
            return notification_url

        with self.lock:
            notification_urls = self.__data['settings']['application'].get('notification_urls', [])

            if notification_url in notification_urls:
                return notification_url

            # Append and update the datastore
            notification_urls.append(notification_url)
            self.__data['settings']['application']['notification_urls'] = notification_urls

        self.commit()
        return notification_url

    # Schema update methods moved to store/updates.py (DatastoreUpdatesMixin)
    # This includes: get_updates_available(), run_updates(), and update_1() through update_26()
