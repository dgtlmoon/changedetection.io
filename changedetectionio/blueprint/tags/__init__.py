import threading
from flask import Blueprint, request, render_template, flash, url_for, redirect
from flask_babel import gettext
from loguru import logger

from changedetectionio.blueprint.tags.colour import safe_css_colour, tag_display_colours
from changedetectionio.store import ChangeDetectionStore
from changedetectionio.flask_app import login_optionally_required
from changedetectionio.listing_scope import one_listing
from changedetectionio.llm.evaluator import get_llm_config as _get_llm_config, is_llm_features_disabled


from changedetectionio.model.Tag import group_name_has_separator

def construct_blueprint(datastore: ChangeDetectionStore):
    tags_blueprint = Blueprint('tags', __name__, template_folder="templates")

    # Used by any template that writes a tag colour into a <style> block
    tags_blueprint.add_app_template_filter(safe_css_colour, 'safe_css_colour')
    # The colours of a group's label, for a template that shows a group outside the watch list
    tags_blueprint.add_app_template_filter(tag_display_colours, 'tag_display_colours')

    @tags_blueprint.route("/list", methods=['GET'])
    @login_optionally_required
    def tags_overview_page():
        from .form import SingleTag
        add_form = SingleTag(request.form)

        # By name whatever its capitals: "apple" before "Zebra"
        sorted_tags = sorted(datastore.data['settings']['application'].get('tags').items(), key=lambda x: (x[1].get('title') or '').casefold())

        from collections import Counter

        # Also the watches a group applies to by its URL patterns, as in the watch list
        with one_listing():
            tag_count = Counter(tag for watch_uuid in list(datastore.data['watching'])
                                for tag in datastore.get_all_tags_for_watch(watch_uuid))

        from changedetectionio import processors
        output = render_template("groups-overview.html",
                                 app_rss_token=datastore.data['settings']['application'].get('rss_access_token'),
                                 available_tags=sorted_tags,
                                 extra_title=f" - {gettext('Groups')}",
                                 section_title=gettext('Groups'),
                                 form=add_form,
                                 generate_tag_colors=processors.generate_processor_badge_colors,
                                 tag_count=tag_count,
                                 wcag_text_color=processors.wcag_text_color,
                                 )

        return output

    @tags_blueprint.route("/add", methods=['POST'])
    @login_optionally_required
    def form_tag_add():
        from .form import SingleTag
        add_form = SingleTag(request.form)

        if not add_form.validate():
            for widget, l in add_form.errors.items():
                flash(','.join(l), 'error')
            return redirect(url_for('tags.tags_overview_page'))

        title = request.form.get('name').strip()

        if group_name_has_separator(title):
            flash(gettext("A group name cannot have a comma in it, commas are what goes between several groups."), "error")
            return redirect(url_for('tags.tags_overview_page'))

        if datastore.tag_exists_by_name(title):
            flash(gettext('The tag "{}" already exists').format(title), "error")
            return redirect(url_for('tags.tags_overview_page'))

        new_uuid = datastore.add_tag(title)
        flash(gettext("Tag added"))

        # "Add & Edit"
        if new_uuid and request.form.get('add_and_edit_submit_button') is not None:
            return redirect(url_for('tags.form_tag_edit', uuid=new_uuid))

        return redirect(url_for('tags.tags_overview_page'))

    def _group(uuid):
        """(uuid, the group), the group is None when there is none with that uuid: it was deleted in another tab, or
        the address was made up. 'first' is the group that was added last, None when there are no groups."""
        tags = datastore.data['settings']['application']['tags']
        if uuid == 'first':
            uuid = next(reversed(tags), None)
        return uuid, tags.get(uuid) if uuid else None

    def _group_not_found(back_to='tags.tags_overview_page'):
        flash(gettext("Tag not found"), "error")
        return redirect(url_for(back_to))

    @tags_blueprint.route("/mute/<uuid_str:uuid>", methods=['POST'])
    @login_optionally_required
    def mute(uuid):
        uuid, tag = _group(uuid)
        if not tag:
            return _group_not_found()
        tag['notification_muted'] = not tag['notification_muted']
        tag.commit()
        # What muting a group does and does not do (notification_service.py): only the group's own
        # notification settings stop being used, its watches still send with their own or the system's
        if tag['notification_muted']:
            flash(gettext("Group '%(title)s' is muted: its own notification settings are not used. Its watches still send with their own or the system notification settings.", title=tag.get('title', '')), 'notice')
        else:
            flash(gettext("Group '%(title)s' is unmuted, its notification settings are used again.", title=tag.get('title', '')), 'notice')
        return redirect(url_for('tags.tags_overview_page'))

    @tags_blueprint.route("/delete/<uuid_str:uuid>", methods=['POST'])
    @login_optionally_required
    def delete(uuid):
        uuid, tag = _group(uuid)
        if not tag:
            return _group_not_found()

        # Delete the tag from settings immediately
        del datastore.data['settings']['application']['tags'][uuid]

        # Remove tag from all watches in background thread to avoid blocking
        def remove_tag_background(tag_uuid):
            """Background thread to remove tag from watches - discarded after completion."""
            removed_count = 0
            try:
                for watch_uuid, watch in datastore.data['watching'].items():
                    if watch.get('tags') and tag_uuid in watch['tags']:
                        watch['tags'].remove(tag_uuid)
                        watch.commit()
                        removed_count += 1
                logger.info(f"Background: Tag {tag_uuid} removed from {removed_count} watches")
            except Exception as e:
                logger.error(f"Error removing tag from watches: {e}")

        # Start daemon thread
        threading.Thread(target=remove_tag_background, args=(uuid,), daemon=True).start()

        flash(gettext("Tag deleted, removing from watches in background"))
        return redirect(url_for('tags.tags_overview_page'))

    @tags_blueprint.route("/unlink/<uuid_str:uuid>", methods=['POST'])
    @login_optionally_required
    def unlink(uuid):
        uuid, tag = _group(uuid)
        if not tag:
            return _group_not_found()

        # Unlink tag from all watches in background thread to avoid blocking
        def unlink_tag_background(tag_uuid):
            """Background thread to unlink tag from watches - discarded after completion."""
            unlinked_count = 0
            try:
                for watch_uuid, watch in datastore.data['watching'].items():
                    if watch.get('tags') and tag_uuid in watch['tags']:
                        watch['tags'].remove(tag_uuid)
                        watch.commit()
                        unlinked_count += 1
                logger.info(f"Background: Tag {tag_uuid} unlinked from {unlinked_count} watches")
            except Exception as e:
                logger.error(f"Error unlinking tag from watches: {e}")

        # Start daemon thread
        threading.Thread(target=unlink_tag_background, args=(uuid,), daemon=True).start()

        flash(gettext("Unlinking tag from watches in background"))
        return redirect(url_for('tags.tags_overview_page'))

    @tags_blueprint.route("/delete_all", methods=['POST'])
    @login_optionally_required
    def delete_all():

        for tag_uuid in list(datastore.data['settings']['application']['tags'].keys()):
# TagsDict 'del' handler will remove the dir
            del datastore.data['settings']['application']['tags'][tag_uuid]


        # Clear tags from all watches in background thread to avoid blocking
        def clear_all_tags_background():
            """Background thread to clear tags from all watches - discarded after completion."""
            cleared_count = 0
            try:
                for watch_uuid, watch in datastore.data['watching'].items():
                    watch['tags'] = []
                    watch.commit()
                    cleared_count += 1
                logger.info(f"Background: Cleared tags from {cleared_count} watches")
            except Exception as e:
                logger.error(f"Error clearing tags from watches: {e}")

        # Start daemon thread
        threading.Thread(target=clear_all_tags_background, daemon=True).start()

        flash(gettext("All tags deleted, clearing from watches in background"))
        return redirect(url_for('tags.tags_overview_page'))

    def _prepare_request_fields(form):
        """Choices for the group's browser and proxy, the same ones a watch is offered."""
        from changedetectionio.model.browser_config import list_watch_browser_choices
        form.fetch_backend.label.text = gettext('Browser')
        form.fetch_backend.choices = [c for c in list_watch_browser_choices(datastore) if c[0] != 'system']
        form.fetch_backend.choices.append(("system", gettext('Not set - Use system settings default')))
        if not form.fetch_backend.data:
            form.fetch_backend.data = 'system'

        proxy_list = datastore.proxy_list
        if proxy_list is None:
            # No proxies configured, nothing to choose from. What the group has stored is left as it is.
            del form.proxy
            del form.proxy_group_mode
        else:
            form.proxy.choices = [('', gettext('Not set'))]
            for key, proxy in proxy_list.items():
                form.proxy.choices.append((key, proxy['label']))
            # Radio needs '' not None, also when the chosen one no longer exists
            if form.proxy.data not in proxy_list:
                form.proxy.data = ''

    @tags_blueprint.route("/edit/<uuid_str:uuid>", methods=['GET'])
    @login_optionally_required
    def form_tag_edit(uuid):
        from changedetectionio.blueprint.tags.form import group_restock_settings_form
        uuid, default = _group(uuid)
        if not default:
            return _group_not_found(back_to='watchlist.index')

        # Plugin sections (hook settings_form_section, scope 'tag'), saved in plugin_settings
        from changedetectionio.plugin_settings import form_class_with_sections, form_data_with_sections, get_settings_sections
        plugin_sections = get_settings_sections('tag')
        form = form_class_with_sections(group_restock_settings_form, plugin_sections)(
                                       formdata=request.form if request.method == 'POST' else None,
                                       data=form_data_with_sections(default, plugin_sections, default.get('plugin_settings'))
                                            if plugin_sections else default,
                                       extra_notification_tokens=datastore.get_unique_notification_tokens_available(),
                                       default_system_settings = datastore.data['settings'],
                                       )
        _prepare_request_fields(form)

        # Bridge API-stored processor_config_* values into the form's FormField sub-forms.
        # The API stores processor_config_restock_diff in the tag dict; find the matching
        # FormField by checking which one's sub-fields cover the config keys.
        from wtforms.fields.form import FormField as WTFormField
        for key, value in default.items():
            if not key.startswith('processor_config_') or not isinstance(value, dict):
                continue
            for form_field in form:
                if isinstance(form_field, WTFormField) and all(k in form_field.form._fields for k in value):
                    for sub_key, sub_value in value.items():
                        sub_field = form_field.form._fields.get(sub_key)
                        if sub_field is not None:
                            sub_field.data = sub_value
                    break

        from zoneinfo import available_timezones
        from changedetectionio.model.browser_config import list_user_variation_ids
        template_args = {
            'available_timezones': sorted(available_timezones()),
            'timezone_default_config': datastore.data['settings']['application'].get('scheduler_timezone_default'),
            'data': default,
            'form': form,
            # {id: engine short name} of the browsers the user added, so the picker links them
            'browser_variation_ids': list_user_variation_ids(datastore),
            'watch': default,
            'extra_notification_token_placeholder_info': datastore.get_unique_notification_token_placeholders_available(),
            'llm_configured': bool(_get_llm_config(datastore)),
            # Tells the shared AI include it is rendering a group, not a watch — `watch` above
            # is this tag, so it cannot be used to tell the two apart.
            'llm_group_edit': True,
        }

        # The group form is always the restock form, rendered as real template files so its text is translatable (#4612)
        included_content = render_template("edit-tag-extra-form.html",
                                           extra_form_template=form.extra_form_template(),
                                           **template_args)

        # Watches whose URL currently matches this tag's pattern
        matching_watches = {
            w_uuid: watch
            for w_uuid, watch in datastore.data['watching'].items()
            if default.matches_url(watch.get('url', ''))
        }

        output = render_template("edit-tag.html",
                                 extra_form_content=included_content,
                                 extra_tab_content=form.extra_tab_content() if form.extra_tab_content() else None,
                                 llm_features_disabled=is_llm_features_disabled(),
                                 matching_watches=matching_watches,
                                 settings_application=datastore.data['settings']['application'],
                                 plugin_settings_sections=plugin_sections,
                                 # Same wording as the heading above the tabs
                                 extra_title=f" - {gettext('Group: %(name)s', name=default.get('title', ''))}",
                                 section_title=gettext('Group: %(name)s', name=default.get('title', '')),
                                 **template_args
                                 )

        return output


    @tags_blueprint.route("/edit/<uuid_str:uuid>", methods=['POST'])
    @login_optionally_required
    def form_tag_edit_submit(uuid):
        from changedetectionio.blueprint.tags.form import group_restock_settings_form
        # Deleted in another tab while this page was open: the same answer as opening the page for it
        uuid, tag = _group(uuid)
        if not tag:
            return _group_not_found(back_to='watchlist.index')

        from changedetectionio.plugin_settings import form_class_with_sections, get_settings_sections, save_sections
        plugin_sections = get_settings_sections('tag')
        form = form_class_with_sections(group_restock_settings_form, plugin_sections)(
                               formdata=request.form if request.method == 'POST' else None,
                               data=tag,
                               extra_notification_tokens=datastore.get_unique_notification_tokens_available()
                               )
        # A name with a comma in it: not as a new name. A group that has one from before can keep it.
        new_title = (request.form.get('title') or '').strip()
        if tag and group_name_has_separator(new_title) and new_title != (tag.get('title') or '').strip():
            flash(gettext("A group name cannot have a comma in it, commas are what goes between several groups."), "error")
            return redirect(url_for('tags.form_tag_edit', uuid=uuid))

        # The same as adding a group: it needs a name, and not the one of another group
        if tag and 'title' in request.form:
            problem = datastore.group_title_problem(new_title, uuid)
            if problem == 'empty':
                flash(f"{form.title.label.text}: {gettext('Field is required.')}", "error")
            elif problem == 'exists':
                flash(gettext('The tag "{}" already exists').format(new_title), "error")
            if problem:
                return redirect(url_for('tags.form_tag_edit', uuid=uuid))

        # The form is a watch's form with the group's fields added, so validating all of it would fail on fields
        # a group's page does not have (the URL..). Validate what was sent: nothing is saved on trust - an
        # invalid notification URL or template is refused here and not found out when a notification is sent,
        # and tag_colour is rendered into a <style> block, where anything but a hex colour is CSS injection.
        # The choices of the fetch method and proxy are the ones the page offered.
        _prepare_request_fields(form)
        invalid = False
        for name, field in form._fields.items():
            if name in request.form and not field.validate(form):
                invalid = True
                # (A message can be a lazy translation, not a str)
                for message in field.errors:
                    flash(f"{field.label.text}: {message}", 'error')
        if invalid:
            return redirect(url_for('tags.form_tag_edit', uuid=uuid))

        # (With no proxies configured the proxy fields are not on the page and were taken off the form above, what
        # the group has stored is kept)
        changes = dict(form.data)
        if 'title' in request.form:
            changes['title'] = new_title
        if 'proxy' in changes and not changes['proxy']:
            changes['proxy'] = None

        # Not saved when it would have a watch follow two groups that say different things
        from changedetectionio.model.group_settings import WatchConfigConflict, check_group_change_for_conflicts
        try:
            check_group_change_for_conflicts(datastore, uuid, changes)
        except WatchConfigConflict as e:
            flash(e.message, 'error')
            return redirect(url_for('tags.form_tag_edit', uuid=uuid))

        tag.update(changes)
        # Plugin sections go into plugin_settings, not next to the group's own fields
        problem = save_sections(form, plugin_sections, tag)
        if problem:
            flash(problem, 'error')
        tag.commit()

        # Clear checksums for all watches using this tag to force reprocessing
        # Tag changes affect inherited configuration
        cleared_count = datastore.group_was_changed(uuid)
        logger.info(f"Tag {uuid} updated, cleared {cleared_count} watch checksums")

        flash(gettext("Updated"))

        return redirect(url_for('tags.tags_overview_page'))


    return tags_blueprint
