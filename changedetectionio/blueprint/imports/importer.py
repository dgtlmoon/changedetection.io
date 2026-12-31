from abc import abstractmethod
import re
import time
from wtforms import ValidationError
from loguru import logger
from flask_babel import gettext

from changedetectionio.forms import validate_url

# A jinja2 block in a watch URL can legitimately contain spaces
# (eg. "https://example.com/?date={% now 'utc', '%d' %}"), so the space that separates
# the URL from its tags can only be one that sits OUTSIDE of such a block.
JINJA2_BLOCK_PATTERN = re.compile(r'\{%.*?%\}|\{\{.*?\}\}', re.DOTALL)


def split_url_and_tags(line):
    """Split a "<url> <tags>" import line on the first space outside any jinja2 block.

    Returns (url, tags), tags is "" when the line has no separating space.
    """
    # Blank out the jinja2 blocks so their spaces can't be mistaken for the separator,
    # keeping the length the same so the offset still maps back to the original line.
    masked = JINJA2_BLOCK_PATTERN.sub(lambda m: '_' * len(m.group(0)), line)
    idx = masked.find(' ')
    if idx == -1:
        return line, ""

    return line[:idx], line[idx + 1:]


class Importer():
    remaining_data = []
    new_uuids = []
    good = 0

    def __init__(self):
        self.new_uuids = []
        self.good = 0
        self.remaining_data = []
        self.import_profile = None
        self.limit_reported = False

    @abstractmethod
    def run(self,
            data,
            flash,
            datastore):
        pass

    def watch_limit_hit(self, datastore, flash):
        """True once PAGE_WATCH_LIMIT leaves no room - the caller must then stop importing.

        Asked before each add_watch() so the limit is reported once for the whole file.
        add_watch() would otherwise flash the same error again for every remaining row.
        """
        if not datastore.watch_limit_reached():
            return False

        if not self.limit_reported:
            self.limit_reported = True
            flash(datastore.watch_limit_message(), 'error')

        return True


class import_url_list(Importer):
    """
    Imports a list, can be in <code>https://example.com tag1, tag2, last tag</code> format
    """
    def run(self,
            data,
            flash,
            datastore,
            processor=None
            ):

        from changedetectionio.pluggy_interface import processor_for_url
        from changedetectionio.processors import get_default_processor
        default_processor = get_default_processor()

        urls = data.split("\n")
        good = 0
        now = time.time()

        if (len(urls) > 5000):
            flash(gettext("Importing 5,000 of the first URLs from your list, the rest can be imported again."))

        for idx, url in enumerate(urls):
            url = url.strip()
            if not len(url):
                continue

            tags = ""

            # 'tags' should be a csv list after the URL
            url, tags = split_url_and_tags(url)

            # Flask wtform validators wont work with basic auth, use validators package
            # Up to 5000 per batch so we dont flood the server
            # @todo validators.url will fail when you add your own IP etc
            if len(url) and 'http' in url.lower() and good < 5000:
                if self.watch_limit_hit(datastore, flash):
                    # Hand back every line we didn't get to (originals, tags included) so they
                    # land in the textarea to retry once there's room
                    self.remaining_data.extend(u.strip() for u in urls[idx:] if u.strip())
                    break

                extras = None
                if processor:
                    # There is one choice for the whole list, so when that is still the default a plugin may know better for some
                    suggested = processor_for_url(url, datastore) if processor == default_processor else None
                    extras = {'processor': suggested or processor}
                new_uuid = datastore.add_watch(url=url.strip(), tag=tags, save_immediately=False, extras=extras)

                if new_uuid:
                    # Straight into the queue.
                    self.new_uuids.append(new_uuid)
                    good += 1
                    continue

            # Worked past the 'continue' above, append it to the bad list
            if self.remaining_data is None:
                self.remaining_data = []
            self.remaining_data.append(url)

        flash(gettext("{count} Imported from list in {duration}s, {skipped_count} Skipped.").format(count=good, duration=f"{time.time() - now:.2f}", skipped_count=len(self.remaining_data)))


class import_distill_io_json(Importer):
    def run(self,
            data,
            flash,
            datastore,
            ):

        import json
        good = 0
        now = time.time()
        self.new_uuids=[]

        # @todo Use JSONSchema like in the API to validate here.
        
        try:
            data = json.loads(data.strip())
        except json.decoder.JSONDecodeError:
            flash(gettext("Unable to read JSON file, was it broken?"), 'error')
            return

        if not data.get('data'):
            flash(gettext("JSON structure looks invalid, was it broken?"), 'error')
            return

        for d in data.get('data'):
            d_config = json.loads(d['config'])
            extras = {'title': d.get('name', None)}

            if len(d['uri']) and good < 5000:
                if self.watch_limit_hit(datastore, flash):
                    break

                try:
                    # @todo we only support CSS ones at the moment
                    if d_config['selections'][0]['frames'][0]['excludes'][0]['type'] == 'css':
                        extras['subtractive_selectors'] = [d_config['selections'][0]['frames'][0]['excludes'][0]['expr']]
                except KeyError:
                    pass
                except IndexError:
                    pass
                extras['include_filters'] = []
                try:
                    if d_config['selections'][0]['frames'][0]['includes'][0]['type'] == 'xpath':
                        extras['include_filters'].append('xpath:' + d_config['selections'][0]['frames'][0]['includes'][0]['expr'])
                    else:
                        extras['include_filters'].append(d_config['selections'][0]['frames'][0]['includes'][0]['expr'])
                except KeyError:
                    pass
                except IndexError:
                    pass

                new_uuid = datastore.add_watch(url=d['uri'].strip(),
                                               tag=",".join(d.get('tags', [])),
                                               extras=extras,
                                               save_immediately=False)

                if new_uuid:
                    # Straight into the queue.
                    self.new_uuids.append(new_uuid)
                    good += 1

        flash(gettext("{count} Imported from Distill.io in {duration}s, {skipped_count} Skipped.").format(count=len(self.new_uuids), duration=f"{time.time() - now:.2f}", skipped_count=len(self.remaining_data)))


class import_xlsx_wachete(Importer):

    def run(self,
            data,
            flash,
            datastore,
            ):

        good = 0
        now = time.time()
        self.new_uuids = []

        from openpyxl import load_workbook

        try:
            wb = load_workbook(data)
        except Exception as e:
            # @todo correct except
            flash(gettext("Unable to read export XLSX file, something wrong with the file?"), 'error')
            return

        # Column titles of the first row, a column without one is left out
        column_titles = {}
        for header in next(wb.active.iter_rows(min_row=1, max_row=1), []):
            title = str(header.value).strip().lower() if header.value is not None else ''
            if title:
                column_titles[header.column] = title

        for row_id, row in enumerate(wb.active.iter_rows(min_row=2), start=2):
            try:
                extras = {}
                data = {}
                for cell in row:
                    if cell.value is None:
                        continue
                    column_title = column_titles.get(cell.column)
                    if not column_title:
                        # Nothing says what this cell is, don't lose the whole row over it
                        continue
                    data[column_title] = cell.value

                # Forced switch to webdriver/playwright/etc
                dynamic_wachet = str(data.get('dynamic wachet', '')).strip().lower()  # Convert bool to str to cover all cases
                # libreoffice and others can have it as =FALSE() =TRUE(), or bool(true)
                if 'true' in dynamic_wachet or dynamic_wachet == '1':
                    extras['fetch_backend'] = 'html_webdriver'
                elif 'false' in dynamic_wachet or dynamic_wachet == '0':
                    extras['fetch_backend'] = 'html_requests'

                if data.get('xpath'):
                    # @todo split by || ?
                    extras['include_filters'] = [data.get('xpath')]
                if data.get('name'):
                    extras['title'] = data.get('name').strip()
                if data.get('interval (min)'):
                    minutes = int(data.get('interval (min)'))
                    hours, minutes = divmod(minutes, 60)
                    days, hours = divmod(hours, 24)
                    weeks, days = divmod(days, 7)
                    extras['time_between_check'] = {'weeks': weeks, 'days': days, 'hours': hours, 'minutes': minutes, 'seconds': 0}

                # At minimum a URL is required.
                if data.get('url'):
                    try:
                        validate_url(data.get('url'))
                    except ValidationError as e:
                        logger.error(f">> Import URL error {data.get('url')} {str(e)}")
                        flash(gettext("Error processing row number {}, URL value was incorrect, row was skipped.").format(row_id), 'error')
                        # Don't bother processing anything else on this row
                        continue

                    if self.watch_limit_hit(datastore, flash):
                        break

                    new_uuid = datastore.add_watch(url=data['url'].strip(),
                                                   extras=extras,
                                                   tag=data.get('folder'),
                                                   save_immediately=False)
                    if new_uuid:
                        # Straight into the queue.
                        self.new_uuids.append(new_uuid)
                        good += 1
            except Exception as e:
                logger.error(e)
                flash(gettext("Error processing row number {}, check all cell data types are correct, row was skipped.").format(row_id), 'error')

        flash(gettext("{count} imported from Wachete .xlsx in {duration}s").format(count=len(self.new_uuids), duration=f"{time.time() - now:.2f}"))


class import_xlsx_custom(Importer):

    def run(self,
            data,
            flash,
            datastore,
            ):

        good = 0
        now = time.time()
        self.new_uuids = []

        from openpyxl import load_workbook

        try:
            wb = load_workbook(data)
        except Exception as e:
            # @todo correct except
            flash(gettext("Unable to read export XLSX file, something wrong with the file?"), 'error')
            return

        # @todo cehck atleast 2 rows, same in other method
        from changedetectionio.forms import validate_url
        for row_i, row in enumerate(wb.active.iter_rows(), start=1):
            try:
                url = None
                tags = None
                extras = {}

                for cell in row:
                    if not self.import_profile.get(cell.col_idx):
                        continue
                    if not cell.value:
                        continue

                    cell_map = self.import_profile.get(cell.col_idx)

                    cell_val = str(cell.value).strip()  # could be bool

                    if cell_map == 'url':
                        url = cell.value.strip()
                        try:
                            validate_url(url)
                        except ValidationError as e:
                            logger.error(f">> Import URL error {url} {str(e)}")
                            flash(gettext("Error processing row number {}, URL value was incorrect, row was skipped.").format(row_i), 'error')
                            # Don't bother processing anything else on this row
                            url = None
                            break
                    elif cell_map == 'tag':
                        tags = cell.value.strip()
                    elif cell_map == 'include_filters':
                        # @todo validate?
                        extras['include_filters'] = [cell.value.strip()]
                    elif cell_map == 'interval_minutes':
                        hours, minutes = divmod(int(cell_val), 60)
                        days, hours = divmod(hours, 24)
                        weeks, days = divmod(days, 7)
                        extras['time_between_check'] = {'weeks': weeks, 'days': days, 'hours': hours, 'minutes': minutes, 'seconds': 0}
                    else:
                        extras[cell_map] = cell_val

                # At minimum a URL is required.
                if url:
                    if self.watch_limit_hit(datastore, flash):
                        break

                    new_uuid = datastore.add_watch(url=url,
                                                   extras=extras,
                                                   tag=tags,
                                                   save_immediately=False)
                    if new_uuid:
                        # Straight into the queue.
                        self.new_uuids.append(new_uuid)
                        good += 1
            except Exception as e:
                logger.error(e)
                flash(gettext("Error processing row number {}, check all cell data types are correct, row was skipped.").format(row_i), 'error')

        flash(gettext("{count} imported from custom .xlsx in {duration}s").format(count=len(self.new_uuids), duration=f"{time.time() - now:.2f}"))


class import_sitemap_xml(Importer):
    """Every page of a sitemap, given by its address or its XML (data), and of all the sitemaps listed in it"""
    MAX_WATCHES = 5000  # As for the list of URLs, so we dont flood the server
    failed = False
    nothing_matched = False

    def run(self,
            data,
            flash,
            datastore,
            sitemap_url='',
            tag='',
            only_urls=''
            ):
        """only_urls: import only the pages with one of these in their URL, written as the URL patterns of a group"""
        from changedetectionio.blueprint.imports.sitemap import SitemapReader, fetcher_for_import, is_page_url
        from changedetectionio.model.Tag import url_matcher_for
        from changedetectionio.proxy_url import redact_proxy_url
        from changedetectionio.validate_url import is_safe_valid_url

        now = time.time()
        skipped = 0
        is_wanted = url_matcher_for(only_urls)
        not_wanted = 0
        # So that the same sitemap can be imported again: for the rest of a large one, or later for its new pages
        already_watched = {watch.get('url') for watch in list(datastore.data['watching'].values())}

        reader = SitemapReader(fetch=fetcher_for_import(datastore))
        for url in reader.urls(sitemap_url=sitemap_url, xml=data):
            if is_wanted and not is_wanted(url.lower()):
                not_wanted += 1
                continue
            if url in already_watched or not is_page_url(url) or not is_safe_valid_url(url):
                skipped += 1
                continue
            if len(self.new_uuids) >= self.MAX_WATCHES:
                flash(gettext("Importing 5,000 of the first URLs from the sitemap, import it again for the rest."))
                break
            if self.watch_limit_hit(datastore, flash):
                break
            new_uuid = datastore.add_watch(url=url, tag=tag, save_immediately=False)
            if new_uuid:
                self.new_uuids.append(new_uuid)

        if reader.out_of_time:
            flash(gettext("Not all sitemaps were read, it took too long. Import the missing ones by their own URL."), 'error')

        # Not one message for each, there can be hundreds
        for url, error in reader.errors[:3]:
            flash(gettext("Could not read {url}: {error}").format(url=redact_proxy_url(url) or 'XML', error=error), 'error')
        if len(reader.errors) > 3:
            flash(gettext("{count} more sitemaps could not be read").format(count=len(reader.errors) - 3), 'error')

        self.nothing_matched = bool(not_wanted and not skipped and not self.new_uuids)
        if self.nothing_matched:
            flash(gettext("None of the {count} pages in the sitemap has this in its URL: {text}").format(count=not_wanted, text=only_urls), 'error')

        self.failed = bool(reader.errors or reader.out_of_time or self.nothing_matched)
        if self.failed and not self.new_uuids and not skipped:
            # The error says it all, "0 Imported" would be shown on top of it
            return
        flash(gettext("{count} Imported from sitemap in {duration}s, {skipped_count} Skipped.").format(count=len(self.new_uuids), duration=f"{time.time() - now:.2f}", skipped_count=skipped + not_wanted))
