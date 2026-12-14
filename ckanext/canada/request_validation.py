import re
import time

from flask import request
from ckan.plugins.toolkit import _, abort


def _timestamp(value: str) -> bool:
    # datetime.fromtimestamp() overflows on huge values
    return bool(re.fullmatch(r'\d{1,12}(\.\d{1,9})?', value)) and \
        float(value) <= time.time() + 86400


def _limit(value: str) -> bool:
    return value.isdigit() and 1 <= int(value) <= 250


def _query(value: str) -> bool:
    return len(value) <= 200 and '\x00' not in value


RULES = {
    'activity.dashboard': {
        'before': _timestamp,
        'after': _timestamp,
        'type': lambda v: v in ('', 'dataset', 'user', 'group', 'organization'),
    },
    'user.index': {'q': _query, 'limit': _limit},
    'canada.organization_autocomplete': {'q': _query, 'limit': _limit},
}


def validate_request_parameters():
    for name, check in RULES.get(request.endpoint, {}).items():
        if not all(check(v) for v in request.args.getlist(name)):
            abort(400, _('Invalid request parameter.'))
    if request.endpoint == 'recombinant.preview_table':
        org = (request.view_args or {}).get('owner_org', '')
        if not re.fullmatch(r'[a-z0-9_-]{1,100}', org):
            abort(400, _('Invalid request parameter.'))
