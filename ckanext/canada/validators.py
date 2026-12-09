import re
import unicodedata
from six import text_type
import geojson
from geomet import wkt
import json
import uuid
from datetime import datetime
from urllib.parse import urlparse, urlunparse

from typing import Any, cast, Dict
from ckan.types import (
    Context,
    FlattenKey,
    FlattenDataDict,
    FlattenErrorDict,
    Validator
)

from ckan.plugins.toolkit import (
    _,
    h,
    get_action,
    ValidationError,
    ObjectNotFound,
    config,
    get_validator,
    get_converter,
    Invalid,
    missing,
    asbool
)
from ckan.lib.navl.validators import StopOnError
from ckan.authz import is_sysadmin
from ckan import model
from ckan.lib.helpers import date_str_to_datetime

from ckanext.scheming.helpers import scheming_get_preset
from ckanext.fluent.validators import fluent_text_output, LANG_SUFFIX
from ckanext.security.resource_upload_validator import (
    validate_upload_type, validate_upload_presence
)

from ckanext.canada.helpers import may_publish_datasets

not_empty = get_validator('not_empty')
ignore_missing = get_validator('ignore_missing')
convert_to_extras = get_converter('convert_to_extras')

invalid_api_token_name_match = re.compile(r'[^A-Za-z0-9_\-]')

MIN_TAG_LENGTH = 2
MAX_TAG_LENGTH = 140  # because twitter

# DOI Validation
#
# See: https://www.doi.org/the-identifier/resources/handbook/
# As of 2012, assigned registrant codes can be 3 or 4 digits long.
# NOTE: this does not support ShortDOI (https://shortdoi.org/)
#
# <prefix>/<suffix>
#
# prefix: refers to the DOI namespace (a namespace is allocated to a
#         given service provider). The prefix can contain only numeric
#         values and the "." character which is used to delimit a hierarchical
#         level in the namespace allocation: a one-delimiter prefix
#         (for example, "10.1000") derives from a zero-delimiter prefix ("10").
#         The prefix 10 is allocated to the DOI Foundation.
#
# suffix: is a unique local name in the namespace. Any Unicode 2.0 character
#         can be used in the suffix (there is no practical limitation on
#         the length of a DOI name). This unique string may be an existing identifier,
#         or any unique string chosen by the Registration Agency or the referent
#         owner (registrant). Some limitations should be applied due to
#         DOI HTTPS Links.
#
# https limitations: double quotes (")
#                    single quotes (')
#                    &
#                    ?
#
# Examples: 10.1000/xyz-123
#           10.1109/5.771073
#           10.231/JIM.0b013e31820bab4c
#           10.1016.12.31/nature.S0735-1097(98)2000/12/31/34:7-7
#           10.1002/(SICI)1522-2594(199911)42:5<952::AID-MRM16>3.0.CO;2-S
#
doi_match = re.compile(r'\b(10[.][0-9]{3,}(?:[.][0-9]+)*/(?:(?!["&\'\?])\S)+)$\b')


def get_validator_methods() -> Dict[str, Validator]:
    """
    Returns a dict of registered validation methods.
    """
    return {
        'canada_validate_generate_uuid': canada_validate_generate_uuid,
        'canada_tags': canada_tags,
        'geojson_validator': geojson_validator,
        'email_validator': email_validator,
        'protect_portal_release_date': protect_portal_release_date,
        'canada_copy_from_org_name': canada_copy_from_org_name,
        'user_read_only': user_read_only,
        'user_read_only_json': user_read_only_json,
        'canada_sort_prop_status': canada_sort_prop_status,
        'no_future_date': no_future_date,
        'no_future_date_out_of_draft': no_future_date_out_of_draft,
        'canada_org_title_translated_save': canada_org_title_translated_save,
        'canada_org_title_translated_output': canada_org_title_translated_output,
        'protect_reporting_requirements': protect_reporting_requirements,
        'ati_email_validate': ati_email_validate,
        'isodate': isodate,
        'string_safe': string_safe,
        'string_safe_stop': string_safe_stop,
        'json_string': json_string,
        'json_string_has_en_fr_keys': json_string_has_en_fr_keys,
        'canada_static_charset_tabledesigner': canada_static_charset_tabledesigner,
        'canada_static_rtype_tabledesigner': canada_static_rtype_tabledesigner,
        'canada_guess_resource_format': canada_guess_resource_format,
        'canada_output_none': canada_output_none,
        'protect_registry_access': protect_registry_access,
        'digital_object_identifier': digital_object_identifier,
        'limit_resources_per_dataset': limit_resources_per_dataset,
        'canada_dataset_visibility': canada_dataset_visibility,
        'canada_security_upload_type': canada_security_upload_type,
        'canada_security_upload_presence': canada_security_upload_presence,
        'canada_api_token_name_validator': canada_api_token_name_validator,
        'canada_output_resource_original_url': canada_output_resource_original_url,
        'canada_resource_language_validator': canada_resource_language_validator,
        'canada_datastore_field_info_validator': canada_datastore_field_info_validator,
    }


def protect_portal_release_date(key: FlattenKey,
                                data: FlattenDataDict,
                                errors: FlattenErrorDict,
                                context: Context):
    """
    Ensure the portal_release_date is not changed by an unauthorized user.
    """
    if is_sysadmin(context['user']):
        return
    original = ''
    package = context.get('package')
    if package:
        original = package.extras.get('portal_release_date', '')
    value = data.get(key, '')
    if original == value:
        return

    user = context['user']
    user = model.User.get(user)
    if may_publish_datasets(user):
        return

    if not value:
        # silently replace with the old value when none is sent
        data[key] = original
        return

    errors[key].append("Cannot change value of key from '%s' to '%s'. "
                       'This key is read-only' % (original, value))

    raise StopOnError


def user_read_only(key: FlattenKey,
                   data: FlattenDataDict,
                   errors: FlattenErrorDict,
                   context: Context):
    # sysadmins are free to change fields as they like
    if is_sysadmin(context['user']) and data[key] is not missing:
        return

    assert len(key) == 1, 'only package fields supported user_read_only (not %r)' % key

    package = context.get('package')
    if not package and data[key] is not missing:
        errors[key].append("Only sysadmin may set this value")
        raise StopOnError

    if hasattr(package, key[0]):
        data[key] = getattr(package, key[0])
    elif package:
        data[key] = package.extras.get(key[0], '')


def user_read_only_json(key: FlattenKey,
                        data: FlattenDataDict,
                        errors: FlattenErrorDict,
                        context: Context):
    # sysadmins are free to change fields as they like
    if is_sysadmin(context['user']) and data[key] is not missing:
        return

    assert len(key) == 1, 'only package fields supported user_read_only (not %r)' % key

    package = context.get('package')
    if not package and data[key] is not missing:
        errors[key].append("Only sysadmin may set this value")
        raise StopOnError

    if hasattr(package, key[0]):
        data[key] = json.loads(getattr(package, key[0]))
    elif package and hasattr(package, 'extras'):
        # type_ignore_reason: checking attribute
        data[key] = json.loads(package.extras.get(key[0], 'null'))


def canada_tags(value: Any, context: Context):
    """
    Accept
    - unicode graphical (printable) characters
    - single internal spaces (no double-spaces)

    Reject
    - tags that are too short or too long

    Strip
    - spaces at beginning and end
    """
    value = value.strip()
    if len(value) < MIN_TAG_LENGTH:
        raise Invalid(
            _('Tag "%s" length is less than minimum %s')
            % (value, MIN_TAG_LENGTH))
    if len(value) > MAX_TAG_LENGTH:
        raise Invalid(
            _('Tag "%s" length is more than maximum %i')
            % (value, MAX_TAG_LENGTH))
    if '  ' in value:
        raise Invalid(
            _('Tag "%s" may not contain consecutive spaces') % (value,))

    caution = re.sub(r'[\w ]*', '', value)
    for ch in caution:
        category = unicodedata.category(ch)
        if category.startswith('C'):
            raise Invalid(
                _('Tag "%s" may not contain unprintable character U+%04x')
                % (value, ord(ch)))
        if category.startswith('Z'):
            raise Invalid(
                _('Tag "%s" may not contain separator charater U+%04x')
                % (value, ord(ch)))

    return value


def canada_validate_generate_uuid(value: Any):
    """
    Accept UUID-shaped values or generate a uuid for this
    dataset early so that it may be copied into the name field.
    """
    if not value or value is missing:
        return str(uuid.uuid4())
    try:
        return str(uuid.UUID(value))
    except ValueError:
        raise Invalid(_("Badly formed hexadecimal UUID string"))


# pattern from https://html.spec.whatwg.org/#e-mail-state-(type=email)
email_pattern = re.compile(r"^[a-zA-Z0-9.!#$%&'*+\/=?^_`{|}~-]+@[a-zA-Z0-9]"
                           r"(?:[a-zA-Z0-9-]{0,61}[a-zA-Z0-9])?(?:\.[a-zA-Z0-9]"
                           r"(?:[a-zA-Z0-9-]{0,61}[a-zA-Z0-9])?)*$")


def email_validator(value: Any):
    if value:
        try:
            if not email_pattern.match(value):
                raise Invalid(_('Please enter a valid email address.'))
        except TypeError:
            raise Invalid(_('Please enter a valid email address.'))
    return value


def geojson_validator(value: Any):
    if value:
        try:
            # accept decoded geojson too
            if isinstance(value, str):
                value = json.loads(value)
            shape = geojson.GeoJSON.to_instance(value, strict=True)
            if not shape.is_valid:
                raise ValueError
            wkt.dumps(shape)
        except Exception:
            raise Invalid(_("Invalid GeoJSON"))
        # must store as JSON
        return json.dumps(value)
    return value


def canada_copy_from_org_name(key: FlattenKey,
                              data: FlattenDataDict,
                              errors: FlattenErrorDict,
                              context: Context):
    """
    When org name at publication not provided, copy from owner_org
    """
    value = data[key]
    if value is None or value is missing:
        # fluent_text sets to None/missing
        value = r'{}'
    try:
        json_string(value, context)
    except Invalid as e:
        errors[key].append(e.error)
        return
    if json.loads(value) not in ({}, {'en': '', 'fr': ''}):
        # do not set if there is a value
        return
    org_id = data[('owner_org',)]
    if not org_id:
        # do not set if there is no owner_org
        return
    try:
        org = get_action('organization_show')(cast(Context, dict(context)),
                                              {'id': org_id})
    except ObjectNotFound:
        # do not set if the org does not exist
        return
    data[key] = json.dumps({
        'en': org['title'].split(' | ')[0],
        'fr': org['title'].split(' | ')[-1],
    })


def canada_sort_prop_status(key: FlattenKey,
                            data: FlattenDataDict,
                            errors: FlattenErrorDict,
                            context: Context):
    """
    sort the status composite values by date in ascending order
    """
    # this is complicated because data is flattened
    original = []
    n = 0
    while True:
        if ('status', n, 'date') not in data:
            break
        original.append((
            data['status', n, 'date'],
            # some extra fields to sort by to have stable sorting
            data['status', n, 'reason'],
            data['status', n, 'comments'],
            n
        ))
        n += 1
    newmap = {orig[3]: i for i, orig in enumerate(sorted(original))}
    move = {}
    for f in data:
        if f[0] == 'status' and newmap[f[1]] != f[1]:
            move[f] = data[f]
    for f in move:
        data[('status', newmap[f[1]]) + f[2:]] = move[f]


def no_future_date(value: Any, context: Context):
    if value and value > datetime.today():
        raise Invalid(_("Date cannot be in the future."))
    return value


def no_future_date_out_of_draft(key: FlattenKey,
                                data: FlattenDataDict,
                                errors: FlattenErrorDict,
                                context: Context):
    ready = data.get(('ready_to_publish',))
    if not ready or ready == 'false':
        return
    value = data.get(key)
    if value and value > datetime.today():
        errors[key].append(
            _("Date may not be in the future when "
              "this record is marked ready to publish"))
        raise StopOnError


def canada_org_title_translated_save(key: FlattenKey,
                                     data: FlattenDataDict,
                                     errors: FlattenErrorDict,
                                     context: Context):
    """Saves a piped string into the core title field.
    E.g. "<English Title> | <French Title>"

    Although fluent now supports organizations, a fair amount of
    core features still do not query title translated fields for groups.

    Required by:
        - Organization Index Search
        - Recombinant CSV Output
        - TODO: add any more required-bys
    """
    try:
        title_translated = fluent_text_output(data[key])
        data[('title',)] = title_translated['en'] + ' | ' + title_translated['fr']
    except KeyError:
        raise StopOnError


def canada_org_title_translated_output(key: FlattenKey,
                                       data: FlattenDataDict,
                                       errors: FlattenErrorDict,
                                       context: Context):
    """
    Return a value for the title field in organization
    schema using a multilingual dict in the form EN | FR.
    """
    data[key] = fluent_text_output(data[key])

    k = key[-1]
    new_key = key[:-1] + (k[:-len(LANG_SUFFIX)],)

    if new_key in data:
        data[new_key] = data[key]['en'] + ' | ' + data[key]['fr']


def protect_reporting_requirements(key: FlattenKey,
                                   data: FlattenDataDict,
                                   errors: FlattenErrorDict,
                                   context: Context):
    """
    Ensure the reporting_requirements field is not
    changed by an unauthorized user.
    """
    if is_sysadmin(context['user']):
        return

    original = ''
    org = context.get('group')
    if org:
        original = org.extras.get('reporting_requirements', [])
    value = data.get(key, [])

    if not value:
        data[key] = original
        return
    elif value == original:
        return
    else:
        errors[key].append("Cannot change value of reporting_requirements field"
                           " from '%s' to '%s'. This field is read-only." %
                           (original, value))
        raise StopOnError


def ati_email_validate(key: FlattenKey,
                       data: FlattenDataDict,
                       errors: FlattenErrorDict,
                       context: Context):
    """
    If ATI is checked for the reporting_requirements
    field, ati_email field becomes mandatory
    """
    if 'ati' in data[key] and not data[('ati_email',)]:
        errors[('ati_email',)].append(
            "ATI email is required for organizations "
            "with ATI selected as a reporting requirement")
        raise StopOnError


def isodate(value: Any, context: Context):
    if isinstance(value, datetime):
        return value
    if value == '':
        return None
    try:
        date = date_str_to_datetime(value)
    except (TypeError, ValueError):
        raise Invalid(_('Date format incorrect. Expecting YYYY-MM-DD'))
    return date


def string_safe(value: Any, context: Context):
    if isinstance(value, text_type):
        return value
    elif isinstance(value, bytes):
        # bytes only arrive when core ckan or plugins call
        # actions from Python code
        try:
            return value.decode('utf8')
        except UnicodeDecodeError:
            return value.decode('cp1252')
    else:
        raise Invalid(_('Must be a Unicode string value'))


def string_safe_stop(key: FlattenKey,
                     data: FlattenDataDict,
                     errors: FlattenErrorDict,
                     context: Context):
    value = data.get(key)
    if isinstance(value, text_type):
        data[key] = value
        return
    elif isinstance(value, bytes):
        # bytes only arrive when core ckan or plugins call
        # actions from Python code
        try:
            data[key] = value.decode('utf8')
            return
        except UnicodeDecodeError:
            data[key] = value.decode('cp1252')
            return
    else:
        errors[key].append(_('Must be a Unicode string value'))
        raise StopOnError


def json_string(value: Any, context: Context):
    try:
        json.loads(value)
    except ValueError:
        raise Invalid(_('Must be a JSON string'))
    return value


def json_string_has_en_fr_keys(value: Any, context: Context):
    try:
        decodedValue = json.loads(value)
        if "en" not in decodedValue:
            raise Invalid(_('JSON object must contain \"en\" key'))
        if "fr" not in decodedValue:
            raise Invalid(_('JSON object must contain \"fr\" key'))
    except ValueError:
        raise Invalid(_('Must be a JSON string'))
    return value


def canada_output_none(value: Any):
    """
    A custom output validator.

    Awlays returns None
    """
    return None


def canada_security_upload_type(key: FlattenKey,
                                data: FlattenDataDict,
                                errors: FlattenErrorDict,
                                context: Context):
    url = data.get(key[:-1] + ('url',))
    upload = data.get(key[:-1] + ('upload',))
    resource = {
        'url': url,
        'upload': upload,
    }
    try:
        validate_upload_type(resource)
    except ValidationError as e:
        # allow a fully empty Resource
        if not url and not upload:
            return
        # type_ignore_reason: incomplete typing
        error = e.error_dict['File'][0]  # type: ignore
        raise Invalid(_(error))


def canada_security_upload_presence(key: FlattenKey,
                                    data: FlattenDataDict,
                                    errors: FlattenErrorDict,
                                    context: Context):
    url = data.get(key[:-1] + ('url',))
    upload = data.get(key[:-1] + ('upload',))
    resource = {
        'url': url,
        'upload': upload,
    }
    try:
        validate_upload_presence(resource)
    except ValidationError as e:
        # allow a fully empty Resource
        if not url and not upload:
            return
        # type_ignore_reason: incomplete typing
        error = e.error_dict['File'][0]  # type: ignore
        raise Invalid(_(error))


def canada_static_charset_tabledesigner(key: FlattenKey,
                                        data: FlattenDataDict,
                                        errors: FlattenErrorDict,
                                        context: Context):
    """
    Always sets to UTF-8 if TableDesigner
    """
    url_type = data.get(key[:-1] + ('url_type',))
    if url_type == 'tabledesigner':
        data[key] = 'UTF-8'


def canada_static_rtype_tabledesigner(key: FlattenKey,
                                      data: FlattenDataDict,
                                      errors: FlattenErrorDict,
                                      context: Context):
    """
    Always sets to dataset if TableDesigner
    """
    url_type = data.get(key[:-1] + ('url_type',))
    if url_type == 'tabledesigner':
        data[key] = 'dataset'


def canada_guess_resource_format(key: FlattenKey,
                                 data: FlattenDataDict,
                                 errors: FlattenErrorDict,
                                 context: Context):
    """
    Guesses the resource format based on the url if missing.
    Guesses the resource format based on url change.
    Always sets to CSV if TableDesigner
    """
    url_type = data.get(key[:-1] + ('url_type',))
    if url_type == 'tabledesigner':
        data[key] = 'CSV'
        return

    value = data[key]
    mimetype = None

    # if it is empty, then do the initial guess.
    # we will guess all url types, unlike Core
    # which only checks uploaded files.
    if not value or value is missing:
        url = data.get(key[:-1] + ('url',), '')
        if not url:
            return
        try:
            mimetype = get_action('canada_guess_mimetype')(
                context, {"url": url})
            data[key] = mimetype
        except ValidationError:
            # could not guess the format, use `unknown` for now
            data[key] = 'unknown'
            pass
            # TODO: write script/test to loop file extensions
            #      and check if we can guess them. We need to always
            #      set this to something...
            # errors[key].append(e.error_dict['format'])
            # raise StopOnError

    # if there is a resource id, then it is an update.
    # we can check if the url field value has changed.
    resource_id = data.get(key[:-1] + ('id',))
    if resource_id:
        # get the old/current resource url
        current_resource = model.Resource.get(resource_id)
        current_url = None
        if current_resource:
            current_url = current_resource.url
        new_url = data.get(key[:-1] + ('url',), '')
        if not new_url:
            return
        # ckan core will dictize save Resource urls with `rsplit`
        if current_url != new_url and current_url != new_url.rsplit('/', 1)[-1]:
            try:
                mimetype = get_action('canada_guess_mimetype')(
                    context, {"url": new_url})
                data[key] = mimetype
            except ValidationError:
                # could not guess the format, use `unknown` for now
                data[key] = 'unknown'
                pass
                # TODO: write script/test to loop file extensions
                #      and check if we can guess them. We need to always
                #      set this to something...
                # errors[key].append(e.error_dict['format'])
                # raise StopOnError

    if mimetype:
        preset_field = scheming_get_preset('canada_resource_format')
        fmt_choices = []
        if preset_field and 'choices' in preset_field:
            fmt_choices = preset_field['choices']
        if mimetype not in set(_f['value'] for _f in fmt_choices):
            # guessed mimetype not in Scheming choice list, use `other` for now
            data[key] = 'other'


def protect_registry_access(key: FlattenKey,
                            data: FlattenDataDict,
                            errors: FlattenErrorDict,
                            context: Context):
    """
    Ensure the registry_access field is not changed by an unauthorized user.
    """
    if is_sysadmin(context['user']):
        return

    original = ''
    org_id = data.get(key[:-1] + ('id',))
    org = None
    if org_id:
        org = model.Group.get(org_id)
    if org:
        original = org.extras.get('registry_access', [])

    value = data.get(key, [])

    if not value:
        data[key] = original
        return
    elif value == original:
        return
    else:
        errors[key].append(_("Cannot change value of registry_access field"
                             " from '%s' to '%s'. This field is read-only." %
                             (original, value)))
        raise StopOnError


def digital_object_identifier(value: Any, context: Context) -> Any:
    if not value or value is missing:
        return value
    if not re.match(doi_match, value):
        raise Invalid(_('Invalid value for a digital object identifier.'))
    return value


def limit_resources_per_dataset(key: FlattenKey,
                                data: FlattenDataDict,
                                errors: FlattenErrorDict,
                                context: Context):
    """
    Limits the number of resources per dataset.
    """
    package_id = data.get(key[:-1] + ('id',))

    max_resource_count = config.get(
        'ckanext.canada.max_resources_per_dataset', None)
    if not max_resource_count:
        return

    new_resource_count = len(set(k[1] for k in data.keys() if k[0] == 'resources'))
    if not new_resource_count:
        return

    if new_resource_count > int(max_resource_count):

        # check if a new resource is being added or not, as we need to allow
        # for metadata updates still.
        current_resource_count = model.Session.query(model.Resource.id)\
            .filter(model.Resource.package_id == package_id)\
            .filter(model.Resource.state == 'active').count()
        if not current_resource_count:
            return

        if new_resource_count == current_resource_count:
            # no resources are being added, allow for metadata updates
            return

        errors[('resource_count',)] = [
            _('You can only add up to {max_resource_count} resources to a dataset. '
              'You can segment your resources across multiple datasets or merge your '
              'data to limit the number of resources. Please contact '
              '{support} if you need further assistance.').format(
                  max_resource_count=max_resource_count,
                  support=h.support_email_address(xml_encode=False))]
        raise StopOnError


def canada_api_token_name_validator(value: Any, context: Context):
    """
    Only accept some basic naming conventions. Should not allow any
    special characters or control characters.
    """
    if (
      re.search(invalid_api_token_name_match, value) or
      True in [unicodedata.category(char).startswith('C') for char in value]
    ):
        raise Invalid(_('Invalid name for an API Token. API Token '
                        'names can only contain alphanumeric characters, '
                        'hyphens, and underscores.'))
    return value


def canada_output_resource_original_url(key: FlattenKey,
                                        data: FlattenDataDict,
                                        errors: FlattenErrorDict,
                                        context: Context):
    """
    XLoader saves full qualified URIs by default. Strip domains from them,
    if the file is an upload.
    """
    if h.plugin_loaded('language_domains'):
        # logic is handled in chained package_show in language_domains plugin
        return
    url_type = data.get(key[:-1] + ('url_type',))
    if url_type == 'upload':
        original_url = data[key]
        original_url_parts = urlparse(original_url)
        original_url_path = original_url_parts.path.rstrip('/')
        # strip any possible language dirs
        for _lang in config.get('ckan.locales_offered', ['en']):
            while original_url_path.startswith(f'/{_lang}/'):
                original_url_path = original_url_path[len(f'/{_lang}'):]
        data[key] = urlunparse((
            '',
            '',
            original_url_path,
            original_url_parts.params,
            original_url_parts.query,
            original_url_parts.fragment
        ))


def canada_dataset_visibility(key: FlattenKey,
                              data: FlattenDataDict,
                              errors: FlattenErrorDict,
                              context: Context):
    """
    Based on the old publishing workflow of:
        ready_to_publish=True
        imso_approval=True
        portal_release_date<=datetime.now()

    portal_release_date is already a sysadmin only field, but users
    should be able to re-draft their dataset by setting ready_to_publish=False

    Should also allow API Portal users to post "direct to public" data:
        default_dataset_visibility=private|public

    If there is no portal_release_date, but default_dataset_visibility=public
    then we should assume that the release date should be set to now,
    and the dataset is instantly public.

    NOTE: this should only be used as an __after validator
    """
    non_portal_types = h.recombinant_get_types() + ['prop', 'doc']
    pkg_type = data.get(key[:-1] + ('type',))
    if pkg_type in non_portal_types:
        data[key[:-1] + ('private',)] = True
        return

    current_user_dict = get_action('user_show')({'ignore_auth': True},
                                                {'id': context['user']})
    user_publishes_private = current_user_dict.get(
        'default_dataset_visibility', 'private') == 'private'

    ready_to_publish = data.get(key[:-1] + ('ready_to_publish',))
    imso_approval = data.get(key[:-1] + ('imso_approval',))
    portal_release_date = data.get(key[:-1] + ('portal_release_date',))

    if not user_publishes_private:
        data[key[:-1] + ('ready_to_publish',)] = 'true'
        # type_ignore_reason: incomplete typing
        convert_to_extras(('ready_to_publish',), data, errors, context)  # type: ignore
        data[key[:-1] + ('imso_approval',)] = 'true'
        # type_ignore_reason: incomplete typing
        convert_to_extras(('imso_approval',), data, errors, context)  # type: ignore
        if portal_release_date is None or portal_release_date is missing:
            data[key[:-1] + ('portal_release_date',)] = \
                datetime.today().strftime("%Y-%m-%d")
            # type_ignore_reason: incomplete typing
            convert_to_extras(
                ('portal_release_date',), data, errors, context)  # type: ignore
        data[key[:-1] + ('private',)] = False
        return

    if (
      asbool(ready_to_publish) is True and
      asbool(imso_approval) is True and
      portal_release_date is not None and
      portal_release_date is not missing and
      datetime.strptime(portal_release_date, '%Y-%m-%d') <= datetime.today()
    ):
        data[key[:-1] + ('private',)] = False
        return

    # always default to Private datasets
    data[key[:-1] + ('private',)] = True


def canada_resource_language_validator(value: Any, context: Context) -> Any:
    """
    No linguistic content; Not applicable (zxx) should not be accompanied
    by any other languages.
    """
    if isinstance(value, list) and 'zxx' in value and len(value) > 1:
        raise Invalid(_('Cannot define other languages '
                        'alongside "No linguistic content; Not applicable"'))
    return value


def canada_datastore_field_info_validator(value: Any, context: Context) -> Any:
    """
    Custom validator for resource data datastore field info.

    NOTE: schema the inner fields' info and not top level due to
          current user data dictionaries, and XLoader using info
          for type_override. Must be done in custom validator due
          to subschema behavior.
    """
    if not value or value is missing:
        return {}
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except Exception:
            pass
    if not isinstance(value, dict):
        raise Invalid(_('Expected Dictionary or JSON String'))

    unicode_safe_validator = get_validator('unicode_safe')
    one_of_validator = get_validator('one_of')

    expected_keys = ['type_override', 'label_en', 'label_fr',
                     'notes_en', 'notes_fr']
    # only take expected keys, throwing out everything else.
    value = dict((k, v) for k, v in value.items() if k in expected_keys)
    if 'type_override' in value:
        value['type_override'] = unicode_safe_validator(
            # type_ignore_reason: incomplete typing
            value['type_override'])  # type: ignore
        value['type_override'] = one_of_validator(
            # type_ignore_reason: incomplete typing
            h.get_canada_supported_psql_types())(  # type: ignore
            value['type_override'])
    for k in ['label_en', 'label_fr', 'notes_en', 'notes_fr']:
        if k not in value:
            continue
        # type_ignore_reason: incomplete typing
        value[k] = unicode_safe_validator(value[k])  # type: ignore
    return value
