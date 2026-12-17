#!/usr/bin/env python3
"""
Compiles all the reference data for Service Inventory.

All the required files are in the release of
https://github.com/gcperformance/service-data

https://github.com/gcperformance/service-data/blob/master/src/utils.py
    NOTE: program_list compiles fiscal years, orgs, program_ids, and their labels
    NOTE: sid_registry compiles fiscal years, orgs, service_ids, and their labels
https://github.com/gcperformance/service-data/blob/master/src/export.py
    NOTE: CSV files in the release use semicolon(;) as the delimiter
"""

import os
import re
import csv
import json
import requests
import sys

VERSION_MATCH = re.compile(r'(?i)^v(\d+)$')

ORG_LIST_URI = 'https://open.canada.ca/data/api/action/organization_list'
RELEASE_URI = {
    1: 'https://api.github.com/repos/gcperformance/service-data/releases/latest',
    2: None,
}

SERVICE_ID_OUTPUT_FILE = os.path.join(
    os.path.split(__file__)[0],
    '../ckanext/canada/tables/references/data/ref_service_service_ids.csv')
SERVICE_ID_HEADERS = ['service_id', 'label_en', 'label_fr', 'org_years']

PROGRAM_ID_OUTPUT_FILE = os.path.join(
    os.path.split(__file__)[0],
    '../ckanext/canada/tables/references/data/ref_service_program_ids.csv')
PROGRAM_ID_HEADERS = ['program_id', 'label_en', 'label_fr', 'org_years']

REQUEST_HEADERS = {'User-Agent': 'CKAN/open-gov/service/gen_ref_data'}

WHITE_SPACE_SUBS = re.compile(r'[\xa0\s]+')
TIMESTAMP_MATCH = re.compile(r'^Timestamp:')

ORG_VARIANTS_FILENAME = {
    1: 'org_var.csv',
    2: 'https://raw.githubusercontent.com/gcperformance/utilities/refs/heads/master/goc-org-variants.csv',
}
PROGRAM_IDS_FILENAME = {
    1: 'program_list.csv',
    2: 'https://open.canada.ca/data/dataset/a35cf382-690c-4221-a971-cf0fd189a46f/resource/8d3cd22d-15b0-468a-bb75-c1e736107c45/download/programs.csv',
}
SERVICE_IDS_FILENAME = {
    1: 'sid_registry.csv',
    2: 'https://open.canada.ca/data/dataset/3ac0d080-6149-499a-8b06-7ce5f00ec56c/resource/4c91c306-6a12-41da-b5f4-55b44ce49c5f/download/goc-service-id-registry.csv',
}

NOT_IN_USE = 'id not used'


def _clean_intake_text(text: str) -> str:
    """
    Normalize special characters and extra spaces
    """
    text = text.replace('\u200b', '')  # zero width char
    text = re.sub(WHITE_SPACE_SUBS, ' ', text)
    return text.strip()


def _generate_data(version: int):
    """
    Generate the reference data for Service Inventory

    Gather Program IDs and their English and French names from the directory
    https://api.github.com/repos/gcperformance/service-data/releases/latest/program_list.csv

    Gather Service IDs and their English and French names from
    https://api.github.com/repos/gcperformance/service-data/releases/latest/sid_registry.csv

    NOTE: we only start in the 2018-2019 fiscal year as per Policy.

    NOTE: we take the latest Program Names as the ones to use.
    """
    # get available org abbreviations on open gov
    open_orgs = []
    skipped_orgs = set()
    print('Gathering ogranizations for open.canada.ca')
    with requests.get(ORG_LIST_URI, stream=True, headers=REQUEST_HEADERS) as response:
        open_orgs = response.json()['result']
    assert open_orgs

    # gather the csv download URIs from the latest release
    org_variants_uri = None
    program_ids_uri = None
    service_ids_uri = None
    release_uri = RELEASE_URI[version]
    if release_uri:
        print('Checking files from github release (%s)' % release_uri)
        with requests.get(release_uri, stream=False) as response:
            release_assets = response.json()['assets']
            for f in release_assets:
                if f['name'] == ORG_VARIANTS_FILENAME[version]:
                    org_variants_uri = f['browser_download_url']
                    continue
                if f['name'] == PROGRAM_IDS_FILENAME[version]:
                    program_ids_uri = f['browser_download_url']
                    continue
                if f['name'] == SERVICE_IDS_FILENAME[version]:
                    service_ids_uri = f['browser_download_url']
                    continue
    else:
        print('Not using github release files')
        org_variants_uri = ORG_VARIANTS_FILENAME[version]
        program_ids_uri = PROGRAM_IDS_FILENAME[version]
        service_ids_uri = SERVICE_IDS_FILENAME[version]
    assert org_variants_uri
    assert program_ids_uri
    assert service_ids_uri

    # compile list of Open Canada org abbreviations and Service Inventory org_ids
    org_id_abbr_map = {}
    print('Building organization mapping from %s' % org_variants_uri)
    with requests.get(org_variants_uri, stream=True) as response:
        response.encoding = 'utf-8-sig'
        delimiter = ';' if version == 1 else ','
        c = csv.DictReader(response.iter_lines(decode_unicode=True),
                           delimiter=delimiter)

        assert 'org_name_variant' in c.fieldnames
        assert 'org_id' in c.fieldnames

        for row in c:
            if not row['org_id']:
                continue
            oname = _clean_intake_text(row['org_name_variant'])
            oid = _clean_intake_text(row['org_id'])
            if oname in open_orgs:
                # NOTE: org names can share an ID for historical purposes.
                # e.g. nsira-ossnr,302 is also sirc-csars,302 (abbr,umd)
                # and the Registry may have both abbreviations.
                if oid not in org_id_abbr_map:
                    org_id_abbr_map[oid] = []
                org_id_abbr_map[_clean_intake_text(row['org_id'])].append(oname)
    assert org_id_abbr_map

    # compile map of program_ids
    # NOTE: for v2, base it off of existing SI Team's logic found:
    #       https://github.com/gcperformance/service-data/blob/master/src/utils.py
    #       ala program_list_2
    program_id_map = {}
    print('Building program mapping from %s' % program_ids_uri)
    with requests.get(program_ids_uri, stream=True) as response:
        response.encoding = 'utf-8-sig'
        delimiter = ';' if version == 1 else ','
        c = csv.DictReader(response.iter_lines(decode_unicode=True),
                           delimiter=delimiter)

        keys = {
            'org_id': 'org_id',
            'program_id': 'program_id',
            'latest_valid_fy': 'latest_valid_fy',
            'program_en': 'program_en',
            'program_fr': 'program_fr',
        }
        if version == 1:
            assert 'org_id' in c.fieldnames
            assert 'program_id' in c.fieldnames
            assert 'latest_valid_fy' in c.fieldnames
            assert 'program_en' in c.fieldnames
            assert 'program_fr' in c.fieldnames
        else:
            assert 'organization_id' in c.fieldnames
            assert 'program_code' in c.fieldnames
            assert 'year' in c.fieldnames
            assert 'name_en' in c.fieldnames
            assert 'name_fr' in c.fieldnames
            keys = {
                'org_id': 'organization_id',
                'program_id': 'program_code',
                'latest_valid_fy': 'year',
                'program_en': 'name_en',
                'program_fr': 'name_fr',
            }

        for row in c:
            if version == 2:
                if not row['year']:
                    continue
                _year = _clean_intake_text(row['year'])
                if int(_year) < 2018:
                    continue
                row['year'] = str('%s-%s' % (int(_year), int(_year) + 1))
            if not row[keys['program_id']]:
                continue
            program_id = _clean_intake_text(row[keys['program_id']])
            if not program_id:
                continue
            if program_id not in program_id_map:
                program_id_map[program_id] = {}

            label_en = _clean_intake_text(row[keys['program_en']])
            label_fr = _clean_intake_text(row[keys['program_fr']])
            if 'label_en' not in program_id_map[program_id]:
                # take first occuring label
                program_id_map[program_id]['label_en'] = label_en
            if 'label_fr' not in program_id_map[program_id]:
                # take first occuring label
                program_id_map[program_id]['label_fr'] = label_fr

            org = _clean_intake_text(row[keys['org_id']])
            if org not in org_id_abbr_map:
                # org not in open gov, skip
                if org not in skipped_orgs:
                    print('Organization "%s" not available '
                          'in Open Gov Registry. Skipping...' % org)
                    skipped_orgs.add(org)
                continue
            mapped_orgs = org_id_abbr_map[org]

            for _org in mapped_orgs:
                if 'org_years' not in program_id_map[program_id]:
                    program_id_map[program_id]['org_years'] = {}
                if _org not in program_id_map[program_id]['org_years']:
                    program_id_map[program_id]['org_years'][_org] = []
                year = _clean_intake_text(row[keys['latest_valid_fy']])
                if year in program_id_map[program_id]['org_years'][_org]:
                    continue
                program_id_map[program_id]['org_years'][_org].append(year)
    assert program_id_map

    sorted_program_id_map = dict(sorted(program_id_map.items()))

    # write program_id ref data
    print('Writing program reference data to %s' % PROGRAM_ID_OUTPUT_FILE)
    with open(PROGRAM_ID_OUTPUT_FILE, 'w') as f:
        writer = csv.DictWriter(f, PROGRAM_ID_HEADERS)
        writer.writeheader()
        for program_id, program_data in sorted_program_id_map.items():
            if 'org_years' not in program_data or not program_data['org_years']:
                print('Program ID "%s" has no assignable open.canada.ca '
                      'Organizations. Removing...' % program_id)
                continue
            writer.writerow({
                'program_id': program_id,
                'label_en': program_data['label_en'],
                'label_fr': program_data['label_fr'],
                'org_years': json.dumps(program_data['org_years'])
                if 'org_years' in program_data else None})

    # write service_id ref data
    service_id_map = {}
    print('Building service mapping from %s' % service_ids_uri)
    with requests.get(service_ids_uri, stream=True) as response:
        response.encoding = 'utf-8-sig'
        delimiter = ','
        c = csv.DictReader(response.iter_lines(decode_unicode=True),
                           delimiter=delimiter)

        # TODO: reimplement fiscal years
        assert 'service_id' in c.fieldnames
        assert 'service_en' in c.fieldnames
        assert 'service_fr' in c.fieldnames
        assert 'org_id' in c.fieldnames
        assert 'date_transferred' in c.fieldnames
        # assert 'fiscal_yr_first' in c.fieldnames
        # assert 'fiscal_yr_latest' in c.fieldnames

        for row in c:
            if not row['service_id']:
                continue
            if row['date_transferred'] and _clean_intake_text(row['date_transferred']):
                continue  # skip Services that were transferred to a different Org
            service_id = _clean_intake_text(row['service_id'])
            if not service_id or re.search(TIMESTAMP_MATCH, service_id):
                continue
            if service_id in service_id_map:
                raise Exception('%s already added...' % service_id)
            if (
              row['service_en'] and
              _clean_intake_text(row['service_en']) == NOT_IN_USE
            ):
                continue  # skip Services that are not assigned
            if service_id not in service_id_map:
                service_id_map[service_id] = {}

            label_en = _clean_intake_text(row['service_en'])
            label_fr = _clean_intake_text(row['service_fr'])
            if 'label_en' not in service_id_map[service_id]:
                # take first occuring label
                service_id_map[service_id]['label_en'] = label_en
            if 'label_fr' not in service_id_map[service_id]:
                # take first occuring label
                service_id_map[service_id]['label_fr'] = label_fr

            org = _clean_intake_text(row['org_id'])
            if org not in org_id_abbr_map:
                # org not in open gov, skip
                if org not in skipped_orgs:
                    print('Organization "%s" not available '
                          'in Open Gov Registry. Skipping...' % org)
                    skipped_orgs.add(org)
                continue
            mapped_orgs = org_id_abbr_map[org]

            # just make same format as program_id
            # org_years to make queries the same
            for _org in mapped_orgs:
                if 'org_years' not in service_id_map[service_id]:
                    service_id_map[service_id]['org_years'] = {}
                if _org not in service_id_map[service_id]['org_years']:
                    service_id_map[service_id]['org_years'][_org] = []
                # TODO: reimplement fiscal years
                # year = _clean_intake_text(row['latest_valid_fy'])
                # if year in service_id_map[service_id]['org_years'][_org]:
                #     continue
                # service_id_map[service_id]['org_years'][_org].append(year)
    assert service_id_map

    sorted_service_id_map = dict(sorted(service_id_map.items()))
    print('Writing service reference data to %s' % SERVICE_ID_OUTPUT_FILE)
    with open(SERVICE_ID_OUTPUT_FILE, 'w') as f:
        writer = csv.DictWriter(f, SERVICE_ID_HEADERS)
        writer.writeheader()
        for service_id, service_data in sorted_service_id_map.items():
            if 'org_years' not in service_data or not service_data['org_years']:
                print('Service ID "%s" has no assignable open.canada.ca '
                      'Organizations. Removing...' % service_id)
                continue
            writer.writerow({
                'service_id': service_id,
                'label_en': service_data['label_en'],
                'label_fr': service_data['label_fr'],
                'org_years': json.dumps(service_data['org_years'])
                if 'org_years' in service_data else None})


if __name__ == '__main__':
    try:
        version = VERSION_MATCH.match(sys.argv[1])
    except IndexError:
        print('Must provide a version: v1 | v2')
        sys.exit(1)
    if not version:
        print('Must provide a version: v1 | v2')
        sys.exit(1)
    else:
        version = int(version.group(1))
    if version > 2:
        print('Only supports versions 1-2')
        sys.exit(1)
    print('Executing v%s generation code...' % version)
    _generate_data(version)
    sys.exit(0)
