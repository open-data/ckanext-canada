# NOTE: used to connect to the SOLR cores for Drupal PD Searches
# NOTE: also used to load special reference data into special datastore tables.
from typing import (
    Optional,
    Union,
    Dict,
    Any,
    List,
    Tuple,
    Generator,
    cast
)
from ckanext.recombinant.types import (
    RecombinantFieldDict,
    RecombinantChromoDict
)

import click
import os
import sys
import hashlib
import calendar
import time
from pysolr import Solr
from babel.numbers import format_currency, format_decimal
from psycopg2.extensions import cursor as PsycopgCursor

from ckanapi import LocalCKAN, NotFound
from ckanext.datastore.backend.postgres import get_write_engine

from ckan.plugins.toolkit import config

from ckanext.recombinant.tables import (
    get_chromo,
    get_dataset_types)
from ckanext.recombinant.errors import RecombinantException
from ckanext.recombinant.read_csv import csv_data_batch
from ckanext.recombinant.helpers import (
    recombinant_choice_fields,
    recombinant_language_text)
from ckanext.canada import model as canada_model

SOLR_MAX_UTF8_LENGTH = 28000
_REMOVE_CONTROL_CODES = dict((x, None) for x in range(32) if x != 10 and x != 13)
BATCH_SIZE = 1000
MONTHS_FR = [
    '',  # "month 0"
    'janvier',
    'février',
    'mars',
    'avril',
    'mai',
    'juin',
    'juillet',
    'août',
    'septembre',
    'octobre',
    'novembre',
    'décembre',
]


def get_commands():
    return pd


def _check_pd_type(pd_type: str):
    if pd_type not in get_dataset_types():
        raise RecombinantException(f'PD Type "{pd_type}" does not exist')


@click.group(short_help="Proactive Disclosure/Publication management commands")
def pd():
    """Proactive Disclosure/Publication management commands.
    """
    pass


@pd.command(short_help="List the available PD types.")
def list_types():
    for pd_type in get_dataset_types():
        click.echo(pd_type)


@pd.command(short_help="Clear all SOLR records.")
@click.argument("pd_type")
def clear(pd_type: str):
    _check_pd_type(pd_type)
    clear_index(pd_type)


@pd.command(short_help="Rebuilds and reindexes all SOLR records.")
@click.argument("pd_type")
@click.option(
    "--lenient",
    is_flag=True,
    help="Allow rebuild from csv files without "
         "checking hat columns match expected columns.",
)
@click.option(
    "-f",
    "--files",
    default=None,
    multiple=True,
    help="CSV file(s) to use as input (or default CKAN DB). "
         "Use PD and PD-nil files for NIL types.",
)
@click.option(
    "-s",
    "--solr-url",
    default=None,
    help="Solr URL for output.",
)
@click.option(
    "-n",
    "--has-nil",
    is_flag=True,
    help="If the PD Type is a NIL type.",
)
def rebuild(pd_type: str,
            files: Optional[List[str]] = None,
            solr_url: Optional[str] = None,
            lenient: Optional[bool] = False,
            has_nil: Optional[bool] = False):
    """
    Rebuilds and reindexes all SOLR records.

    Full Usage:\n
        pd <pd-type> rebuild [--lenient] [-f <file>] [-s <solr-url>]

    For NIL:\n
        pd <pd-type> rebuild [--lenient] [-f <file> <file>] [-s <solr-url>]
    """
    _check_pd_type(pd_type)
    if files:
        if not has_nil and len(files) >= 2:
            raise ValueError('You may only supply one file for non NIL types')
        if len(files) > 2:
            raise ValueError('You may only supply up to two files')
    strict = True
    if lenient:
        strict = False
    _rebuild(pd_type,
             files,
             solr_url,
             strict)


def clear_index(pd_type: str, solr_url: Optional[str] = None,
                commit: Optional[bool] = True):
    conn = solr_connection(pd_type, solr_url)
    conn.delete(q="*:*", commit=commit)


def _rebuild(pd_type: str, csv_files: Optional[List[str]] = None,
             solr_url: Optional[str] = None,
             strict: bool = True):
    """
    Implement rebuild command

    :param csv_file: path to .csv file for input
    :type csv_file: str

    :return: Nothing
    :rtype: None
    """
    clear_index(pd_type, solr_url, False)

    conn = solr_connection(pd_type, solr_url)
    lc = LocalCKAN()
    if csv_files:
        for csv_file in csv_files:
            print(csv_file + ':')
            prev_org = None
            unmatched = None
            _firstpart, filename = os.path.split(csv_file)
            assert filename.endswith('.csv')
            resource_name = filename[:-4]

            chromo = get_chromo(resource_name)

            for org_id, records in csv_data_batch(csv_file, chromo, strict=strict):
                records = [dict((k, safe_for_solr(v)) for k, v in
                           row_dict.items()) for row_dict in records]
                if org_id != prev_org:
                    unmatched = None
                try:
                    org_detail = lc.action.organization_show(id=org_id)
                except NotFound:
                    continue
                print("    {0:s} {1}".format(org_id, len(records)))
                unmatched = _update_records(
                    records, org_detail, conn, resource_name, unmatched)
    else:
        for org in lc.action.organization_list():
            count = 0
            org_detail = lc.action.organization_show(id=org)
            unmatched = None
            for resource_name, records in data_batch(org_detail['id'], lc, pd_type):
                unmatched = _update_records(
                    records, org_detail, conn, resource_name, unmatched)
                count += len(records)
            print(org, count)

    print("commit")
    conn.commit()


def _update_records(records: List[Any],
                    org_detail: Dict[str, Any],
                    conn: Solr,
                    resource_name: str,
                    unmatched: Union[Tuple[
                        Dict[Any, Any], Dict[Any, Any]], None],
                    retry: Optional[bool] = True):
    """
    Update records on solr core

    :param records: record dicts
    :param org_detail: org structure as returned via local CKAN
    :param conn: solr connection
    :param resource_name: type being updated
    :param unmatched: yet-unmatched values for comparing prev/next year

    :returns: new unmatched for next call for same org+resource_name
    """
    chromo = get_chromo(resource_name)
    pk = chromo.get('datastore_primary_key', [])
    org = org_detail['name']
    orghash = hashlib.md5(org.encode('utf-8')).hexdigest()

    def unique_id(r: Dict[str, Any]):
        "return hash, friendly id, partial id"
        s = orghash
        f = org
        p = org
        for k in pk:
            s = hashlib.md5((s + r[k]).encode('utf-8')).hexdigest()
            f += '|' + str(r[k])
            if '|' not in p:
                p += '|' + str(r[k])
        return s, f, p

    out = []

    choice_fields = recombinant_choice_fields(resource_name, all_languages=True)

    if any('solr_compare_previous_year' in f for f in chromo['fields']):
        if not unmatched:
            # previous years, next years
            unmatched = ({}, {})
    else:
        unmatched = None

    # track failed choice fields for debugging
    # and cleaning up old data.
    failed_choices = {}

    def _record_failed_choice(_key: str, _value: str):
        if _key not in failed_choices:
            failed_choices[_key] = {}
        if _value not in failed_choices[_key]:
            failed_choices[_key][_value] = 1
        else:
            failed_choices[_key][_value] += 1

    for r in records:
        unique, friendly, partial = unique_id(r)
        if chromo.get('solr_legacy_ati_ids', False):
            # for compatibility with existing urls
            unique = hashlib.md5((orghash + r.get(
                'request_number', repr((int(r['year']), int(r['month'])))))
                    .encode('utf-8')).hexdigest()

        solrrec = {
            'id': unique,
            'unique_id': friendly,
            'partial_id': partial,
            'org_name_code': org_detail['name'],
            'org_name_en': org_detail['title_translated']['en'],
            'org_name_fr': org_detail['title_translated']['fr'],
            }

        org_fields = chromo.get('solr_org_fields')
        if org_fields:
            for e in org_fields:
                if e in org_detail:
                    solrrec[e] = org_detail[e]

        for f in chromo['fields']:
            key = f['datastore_id']
            value = r.get(key, '')

            facet_range = f.get('solr_dollar_range_facet')
            if facet_range:
                try:
                    float_value = float(value.replace('$', '').replace(',', ''))
                except ValueError:
                    pass
                else:
                    solrrec.update(dollar_range_facet(
                        key,
                        facet_range,
                        float_value))

            sum_to = list_or_none(f.get('solr_sum_to_field'))
            if sum_to:
                for fname in sum_to:
                    sum_to_field(solrrec, fname, value)

            if f.get('datastore_type') == 'date':
                try:
                    value = date2zulu(value)
                    # CM: If this only applies to PD types this should be accurate
                    # CM: This should only apply if valid (as per date2zulu) else NULL
                    if f.get('extract_date_year'):
                        solrrec['date_year'] = value.split('-', 1)[0]
                    if f.get('extract_date_month'):
                        solrrec['date_month'] = value.split('-')[1]
                    if f.get('extract_date_clean'):
                        solrrec['date_clean'] = value
                except ValueError:
                    pass
            elif f.get('extract_date_year'):
                if f.get('datastore_type') == 'year':
                    solrrec['date_year'] = value
                else:
                    try:
                        solrrec['date_year'] = int(value.split('-', 1)[0])
                    except ValueError:
                        pass
            if f.get('extract_double_sortable'):
                try:
                    solrrec['doubl_' + key] = float(value)
                except ValueError:
                    pass

            # limit text values to 28kB for indexing.
            # Solr max 32kB minus a threshold for synonym replacements.
            solrrec[key] = value.encode('utf-8')[:SOLR_MAX_UTF8_LENGTH].decode() if (
                f.get('datastore_type') == 'text' and
                len(value.encode('utf-8')) > SOLR_MAX_UTF8_LENGTH) else value

            choices = choice_fields.get(f['datastore_id'])
            if choices:
                if key.endswith('_code'):
                    key = key[:-5]
                if f.get('datastore_type') == '_text':
                    # special handling for _text types, joining
                    # the multiple choices with semicolons (;)
                    english_choices = []
                    french_choices = []
                    for v in value.split(','):
                        choice = dict(choices).get(v)
                        if (
                          (not choice and v) or
                          (not v and (f.get('form_required')
                                      or f.get('excel_required')))):
                            # not a valid choice, or empty value on a required field
                            _record_failed_choice(key, v)
                        if choice:
                            english_choices.append(
                                recombinant_language_text(choice, 'en'))
                            french_choices.append(
                                recombinant_language_text(choice, 'fr'))
                    solrrec[key + '_en'] = '; '.join(english_choices)
                    solrrec[key + '_fr'] = '; '.join(french_choices)
                else:
                    choice = dict(choices).get(value, {})
                    if (
                      (not choice and value) or
                      (not value and (f.get('form_required') or
                                      f.get('excel_required')))):
                        # not a valid choice, or empty value on a required field
                        _record_failed_choice(key, value)
                    _add_choice(solrrec, key, r, choice, f)

            if f.get('solr_month_names', False):
                solrrec[key] = str(value).zfill(2)
                solrrec[key + '_name_en'] = calendar.month_name[int(value)]
                solrrec[key + '_name_fr'] = MONTHS_FR[int(value)]

        solrrec['text'] = ' '.join(str(v) for v in solrrec.values())

        if 'solr_static_fields' in chromo:
            solrrec.update(chromo['solr_static_fields'])

        ssrf = chromo.get('solr_sum_range_facet')
        if ssrf:
            key = ssrf['sum_field']
            float_value = float(solrrec[key])
            solrrec.update(numeric_range_facet(
                key,
                ssrf['facet_values'],
                float_value))

        if unmatched:
            match_compare_output(solrrec, out, unmatched, chromo)
        else:
            out.append(solrrec)

    if failed_choices:
        for _key, _values in failed_choices.items():
            for _value, _count in _values.items():
                print("    %s -- WARNING: '%s' invalid option '%s' (%s)" % (
                    org_detail['name'], _key, _value, _count))

    if unmatched:
        out.extend(unmatched[1].values())

    import pysolr
    for a in reversed(range(10)):
        try:
            if out:
                conn.add(out, commit=False)
            break
        except pysolr.SolrError:
            if not a or not retry:
                raise
            print("waiting...")
            import time
            time.sleep((10-a) * 5)
            print("retrying...")
    return unmatched


def _add_choice(solrrec: Dict[str, Any],
                key: str,
                record: Dict[str, Any],
                choice: Dict[str, Any],
                field: RecombinantFieldDict):
    """
    add the english+french values for choice to solrrec
    """
    solrrec[key + '_en'] = recombinant_language_text(choice, 'en')
    solrrec[key + '_fr'] = recombinant_language_text(choice, 'fr')

    # lookups used for choices that expand to multiple values
    lookup = []
    if 'lookup' in choice:
        lookup = choice['lookup']
    elif 'conditional_lookup' in choice:
        for conditional in choice['conditional_lookup']:
            if 'column' in conditional:
                column = record[conditional['column']]
                if not column < conditional['less_than']:
                    continue
            lookup = conditional['lookup']
            break
    else:
        return
    solrrec['multi_' + key + '_en'] = [
        recombinant_language_text(field['choices_lookup'][cl], 'en')
        for cl in lookup]
    solrrec['multi_' + key + '_fr'] = [
        recombinant_language_text(field['choices_lookup'][cl], 'fr')
        for cl in lookup]


def date2zulu(yyyy_mm_dd: str) -> str:
    return time.strftime(
        "%Y-%m-%dT%H:%M:%SZ",
        time.gmtime(time.mktime(time.strptime(
            '{0:s} 00:00:00'.format(yyyy_mm_dd),
            "%Y-%m-%d %H:%M:%S"))))


def list_or_none(v: Any) -> Optional[List[str]]:
    """
    None -> None
    "str" -> ["str"]
    ["a", "b"] -> ["a", "b"]
    """
    if v is None:
        return
    # accept list or single field name from config
    if not isinstance(v, list):
        return [v]
    return v


def en_dollars(v: Any) -> str:
    return format_currency(v, 'CAD', locale='en_CA')


def fr_dollars(v: Any) -> str:
    return format_currency(v, 'CAD', locale='fr_CA')


def dollar_range_facet(key: str,
                       facet_range: List[float],
                       float_value: float) -> Dict[str, Any]:
    """
    return solr range fields for dollar float_value in ranges
    given by facet_range, in English and French

    E.g. if facet_range is: [0, 1000, 5000] then resulting facets will be
        "A: $5,000 +"
        "B: $1,000 - $4,999.99"
        "C: $0 - $999.99"
    in English
    """
    last_fac = None
    i = None
    fac = None
    for i, fac in enumerate(facet_range):
        if float_value < fac:
            break
        last_fac = fac
    else:
        return {
            key + '_range': str(i),
            key + '_en': 'A: ' + en_dollars(fac) + '+',
            key + '_fr': 'A: ' + fr_dollars(fac) + ' +'}

    if last_fac is None:
        return {}

    prefix = chr(ord('A') + len(facet_range) - i) + ': '
    return {
        key + '_range': str(i - 1),
        key + '_en': prefix + en_dollars(last_fac) + ' - ' + en_dollars(fac-0.01),
        key + '_fr': prefix + fr_dollars(last_fac) + ' - ' + fr_dollars(fac-0.01)}


def en_numeric(v: Any) -> str:
    return format_decimal(v, locale='en_CA')


def fr_numeric(v: Any) -> str:
    return format_decimal(v, locale='fr_CA')


def numeric_range_facet(key: str,
                        facet_range: List[float],
                        float_value: float) -> Dict[str, Any]:
    """
    return solr range fields for numeric float_value in ranges
    given by facet_range, in English and French

    E.g. if facet_range is: [0, 1000, 5000] then resulting facets will be
        "A: 5,000"
        "B: 1,000 - 4,999"
        "C: 0 - 999"
    in English
    """
    last_fac = None
    i = None
    fac = None
    for i, fac in enumerate(facet_range):
        if float_value < fac:
            break
        last_fac = fac
    else:
        return {
            key + '_range': str(i),
            key + '_en': 'A: ' + en_numeric(fac) + '+',
            key + '_fr': 'A: ' + fr_numeric(fac) + ' +'}

    if last_fac is None:
        return {}

    prefix = chr(ord('A') + len(facet_range) - i) + ': '
    return {
        key + '_range': str(i - 1),
        key + '_en': prefix + en_numeric(last_fac) + ' - ' + en_numeric(fac-1),
        key + '_fr': prefix + fr_numeric(last_fac) + ' - ' + fr_numeric(fac-1)}


def sum_to_field(solrrec: Dict[str, Any],
                 key: str,
                 value: Any):
    """
    modify solrrec dict in-place to add this value to solrrec[key]
    """
    try:
        if isinstance(value, str):
            float_value = float(value.replace(',', ''))
        else:
            float_value = float(value)
    except (ValueError, TypeError):
        return
    try:
        solrrec[key] = float_value + solrrec.get(key, 0)
    except TypeError:
        pass  # None can stay as None


def match_compare_output(solrrec: Dict[str, Any],
                         out: List[Dict[str, Any]],
                         unmatched: Tuple[Dict[Any, Any], Dict[Any, Any]],
                         chromo: RecombinantChromoDict):
    """
    pop matching prev/next records from unmatched, create compare fields
    and append on out
    """
    year = int(solrrec['year'])
    prev_years, next_years = unmatched
    p_rec = prev_years.pop(year - 1, None)
    if p_rec:
        out.append(compare_output(p_rec, solrrec, chromo))
    else:
        next_years[year] = solrrec
    n_rec = next_years.pop(year + 1, None)
    if n_rec:
        out.append(compare_output(solrrec, n_rec, chromo))
    else:
        prev_years[year] = solrrec


def compare_output(prev_solrrec: Dict[str, Any],
                   solrrec: Dict[str, Any],
                   chromo: RecombinantChromoDict):
    """
    process solr_compare_previous_year fields and return solrrec with
    extra sum and change fields added
    """
    out = dict(solrrec)

    for f in chromo['fields']:
        comp = f.get('solr_compare_previous_year')
        if not comp:
            continue
        prev_value = prev_solrrec[f['datastore_id']]
        out[comp['previous_year']] = prev_value
        try:
            float_prev = float(prev_value)
        except ValueError:
            float_prev = None
        try:
            float_cur = float(solrrec[f['datastore_id']])
        except ValueError:
            float_cur = None
        if float_prev is not None and float_cur is not None:
            change = float_cur - float_prev
        else:
            change = None

        out[comp['change']] = change

        if 'sum_previous_year' in comp:
            sp_list = list_or_none(comp['sum_previous_year'])
            if sp_list:
                for sp in sp_list:
                    sum_to_field(out, sp, float_prev)
        if 'sum_change' in comp:
            sum_change = (float_cur or 0) - (float_prev or 0)
            sc_list = list_or_none(comp['sum_change'])
            if sc_list:
                for sc in sc_list:
                    sum_to_field(out, sc, sum_change)

    return out


def solr_connection(ini_prefix: str,
                    solr_url: Optional[str] = None) -> Solr:
    """
    Set up solr connection
    :param ini_prefix: prefix to use in specifying .ini file keys (e.g.,
        ati_summaries to use config setting ati_summaries.solr_url etc.)
    :ptype ini_prefix: str

    :return a solr connection from configured URL, user, password settings
    :rtype object
    """
    if not solr_url:
        url = config.get('{0:s}.solr_url'.format(ini_prefix))
        user = config.get('{0:s}.solr_user'.format(ini_prefix))
        password = config.get('{0:s}.solr_password'.format(ini_prefix))
    else:
        url = solr_url
        user = None
        password = None
    if url is None:
        raise KeyError('{0:s}.solr_url'.format(ini_prefix))
    if user is not None and password is not None:
        # type_ignore_reason: solr user pass may be required for Drupal PD searches
        return Solr(url, http_user=user, http_pass=password)  # type: ignore
    return Solr(url)


def data_batch(org_id: str, lc: LocalCKAN,
               dataset_type: str) -> Generator[Tuple[str, List[Any]], None, None]:
    """
    Generator of dataset dicts for organization with name org

    :param org_id: the id for the organization of interest
    :ptype org_id: str
    :param lc: local CKAN
    :ptype lc: obj
    :param dataset_type: e.g., 'ati', 'pd', etc.
    :ptype dataset_type: str

    generates (resource name, batch of records) tuples
    """
    result = lc.action.package_search(
        q="type:{0:s} owner_org:{1:s}".format(dataset_type, org_id),
        rows=2)['results']

    if not result:
        return
    if len(result) != 1:
        sys.stderr.write('1 record expected for %s %s, found %d' %
                         (dataset_type, org_id, len(result)))

    dataset = result[0]
    for resource in dataset['resources']:
        offset = 0
        while True:
            rval = lc.action.datastore_search(
                resource_id=resource['id'],
                limit=BATCH_SIZE,
                offset=offset)
            records = rval['records']
            if not records:
                break
            offset += len(records)
            yield (resource['name'], records)


def safe_for_solr(s: Optional[str]) -> str:
    """
    return a string that is safe for solr to ingest by removing all
    control characters except for CR and LF
    """
    if s is None:
        return ''
    assert isinstance(s, str)
    return s.translate(_REMOVE_CONTROL_CODES)


def _load_csv_ref_data(table_name: str, columns: List[str],
                       file_path: str,
                       ignore_hash: Optional[bool] = False,
                       verbose: Optional[bool] = False) -> bool:
    """
    Runs a copy_expert to insert CSV data into a DataStore table.
    """
    write_engine = get_write_engine()
    connection = write_engine.raw_connection()
    try:
        cursor = cast(PsycopgCursor, connection.cursor())
        with open(file_path, 'rb') as f:
            f_hash = hashlib.sha256()
            for chunk in iter(lambda: f.read(8192), b''):
                f_hash.update(chunk)
            f_hash = f_hash.hexdigest()
            f.seek(0)  # point zero after hash check
            db_obj = canada_model.RefData.get(table_name=table_name)
            if db_obj and not ignore_hash and db_obj.sha256 == f_hash:
                # no change to the ref data file
                if verbose:
                    click.echo('Ref data file %s has '
                               'not changed. Skipping...' % os.path.basename(f.name))
                return False
            with write_engine.begin() as _connection:
                _connection.execute("SET LOCAL lock_timeout = '5s'")
                _connection.execute('TRUNCATE TABLE "%s"' % table_name)
            canada_model.RefData.upsert(
                table_name=table_name,
                sha256=f_hash)
            try:
                cursor.copy_expert(
                    'COPY "%s" '
                    '(%s) FROM STDIN '
                    "WITH (DELIMITER ',', FORMAT csv, HEADER 1, ENCODING 'UTF8');" % (
                        table_name,
                        ','.join(['"%s"' % f for f in columns])
                    ), f)
            finally:
                cursor.close()
    finally:
        connection.commit()
    return True


@pd.command()
@click.argument("pd_type", required=False)
@click.option('-i', '--ignore-hash', is_flag=True,
              type=click.BOOL, help='Ignore file hashes, forcing a reload of data.')
@click.option('-v', '--verbose', is_flag=True,
              type=click.BOOL, help='Increase verbosity.')
def load_ref_data(pd_type: Optional[str] = None,
                  ignore_hash: Optional[bool] = False,
                  verbose: Optional[bool] = False):
    """
    Loads CSV data into DataStore reference tables.
    """
    if pd_type is None or pd_type == 'service':
        if verbose:
            click.echo('Loading service Service IDs '
                       'into ref_service_service_ids table...')
        service_id_data = os.path.join(
            os.path.split(__file__)[0],
            'tables/references/data/ref_service_service_ids.csv')
        loaded = _load_csv_ref_data('_ref_service_service_ids',
                                    [
                                        'service_id',
                                        'label_en',
                                        'label_fr',
                                        'org_years',
                                    ],
                                    service_id_data,
                                    ignore_hash=ignore_hash,
                                    verbose=verbose)
        if verbose and loaded:
            click.echo('Successfully loaded service Service IDs '
                       'into ref_service_service_ids table')
        if verbose:
            click.echo('Loading service Program IDs '
                       'into ref_service_program_ids table...')
        program_id_data = os.path.join(
            os.path.split(__file__)[0],
            'tables/references/data/ref_service_program_ids.csv')
        loaded = _load_csv_ref_data('_ref_service_program_ids',
                                    [
                                        'program_id',
                                        'label_en',
                                        'label_fr',
                                        'org_years',
                                    ],
                                    program_id_data,
                                    ignore_hash=ignore_hash,
                                    verbose=verbose)
        if verbose and loaded:
            click.echo('Successfully loaded service Program IDs '
                       'into ref_service_program_ids table')
