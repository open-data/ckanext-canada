from contextlib import contextmanager
from flask import has_request_context
from urllib.parse import urlparse
import mimetypes
from rq.job import Job
from rq.exceptions import NoSuchJobError
from pytz import timezone
from logging import getLogger

from typing import Optional, Any, cast, Dict, List, Union
from ckan.types import Context, DataDict, Action, ChainedAction, Schema, ErrorDict

from ckan import model
from ckan.logic import get_or_bust
from ckan.logic.schema import (
    default_create_resource_view_schema_filtered,
    default_update_resource_view_schema_changes,
    default_update_user_schema,
)
from ckan.plugins.toolkit import (
    ValidationError,
    side_effect_free,
    chained_action,
    config,
    ObjectNotFound,
    NotAuthorized,
    _,
    g,
    get_action,
    h,
    asbool,
    get_validator,
)
from ckan.authz import is_sysadmin
from ckan.lib.navl.dictization_functions import validate

from ckanext.scheming.helpers import scheming_get_preset
from ckanext.datastore.backend import DatastoreBackend
from ckanext.datastore.logic.schema import datastore_search_schema
from ckanext.canada.helpers import org_name_from_res_id


MIMETYPES_AS_DOMAINS = [
    'application/x-msdos-program',  # .com
    'application/vnd.lotus-organizer',  # .org
]

JOB_MAPPING = {
    'ckanext.validation.jobs.run_validation_job': {
        'icon': 'fa-check',
        'rid': lambda job_args: job_args.get('id'),
    },
    'ckanext.validation.plugin._remove_unsupported_resource_validation_reports': {
        'icon': 'fa-trash',
        'rid': lambda job_args: job_args,
    },
    'ckanext.xloader.jobs.xloader_data_into_datastore': {
        'icon': 'fa-cloud-arrow-up',
        'rid': lambda job_args: job_args.get('metadata', {}).get('resource_id'),
    },
    'ckanext.xloader.plugin._remove_unsupported_resource_from_datastore': {
        'icon': 'fa-trash',
        'rid': lambda job_args: job_args,
    },
    'ckan.lib.search.jobs.reindex_packages': {
        'icon': 'fa-database',
        'gid': lambda job_kwargs: job_kwargs.get('group_id')
    }
}

log = getLogger(__name__)
ottawa_tz = timezone('America/Montreal')


def get_action_methods() -> Dict[str, Union[Action, ChainedAction]]:
    """
    Returns a dict of registered logic action methods.
    """
    actions = {
        'canada_guess_mimetype': canada_guess_mimetype,
        'resource_view_update': resource_view_update_bilingual,
        'resource_view_create': resource_view_create_bilingual,
        'datastore_run_triggers': canada_datastore_run_triggers,
        'user_update': canada_user_update,
        'user_show': canada_user_show,
        'resource_view_show': canada_resource_view_show,
        'resource_view_list': canada_resource_view_list,
        'job_list': canada_job_list,
        'datastore_search': canada_datastore_search,
        'package_search': canada_package_search,
    }
    # disable actions for logged out users
    actions.update({k: disabled_anon_action for k in [
        'current_package_list_with_resources',
        'user_list',
        'member_list',
        'package_autocomplete',
        'format_autocomplete',
        'user_autocomplete',
        'group_package_show',]})
    try:
        get_action('user_activity_list')({'ignore_auth': True}, {})
        actions.update({k: disabled_anon_action for k in [
            'user_activity_list',
            'group_activity_list',
            'organization_activity_list',]})
    except (ObjectNotFound, KeyError):
        # the activity plugin is not loaded, ignore
        pass
    # disable group & organization bulk actions as they do not support
    # IPackageController and IResourceController implementations.
    actions.update({k: disabled_action for k in [
        'bulk_update_private',
        'bulk_update_public',
        'bulk_update_delete',
        '_bulk_update_dataset',]})
    return actions


def disabled_action(context: Context,
                    data_dict: DataDict) -> Dict[str, Any]:
    """
    Raises a NotFound exception to disable a logic action method.
    """
    raise ObjectNotFound


# type_ignore_reason: incomplete typing
disabled_action.side_effect_free = True  # type: ignore
disabled_action.auth_audit_exempt = True  # type: ignore


@chained_action
def disabled_anon_action(up_func: Action,
                         context: Context,
                         data_dict: DataDict) -> Union[ChainedAction, List[Any]]:
    if (
      not context.get('ignore_auth', False) and
      context.get('user', 'visitor') in ('', 'visitor')):
        return []
    return up_func(context, data_dict)


# type_ignore_reason: incomplete typing
disabled_anon_action.side_effect_free = True  # type: ignore
disabled_anon_action.auth_audit_exempt = True  # type: ignore


@chained_action
def resource_view_create_bilingual(up_func: Action,
                                   context: Context,
                                   data_dict: DataDict) -> ChainedAction:
    # assuming all resource views we used are filtered
    # filter_fields and filter_values have ignore_missing validator
    # so using the filtered schema should be fine here.
    s = default_create_resource_view_schema_filtered()
    # type_ignore_reason: incomplete typing for Schema overload
    return up_func(
        cast(Context, dict(
            context,
            schema=cast(Schema, dict(
                s,  # type: ignore
                title=[get_validator('default')('View'),  # type: ignore
                       get_validator('unicode_safe')],
                title_fr=[get_validator('default')('Vue'),  # type: ignore
                          get_validator('unicode_safe')],
                description=[get_validator('default')(''),  # type: ignore
                             get_validator('unicode_safe')],
                description_fr=[get_validator('default')(''),  # type: ignore
                                get_validator('unicode_safe')],
            )),
        )),
        data_dict
    )


@chained_action
def resource_view_update_bilingual(up_func: Action,
                                   context: Context,
                                   data_dict: DataDict) -> ChainedAction:
    # assuming all resource views we used are filtered
    # filter_fields and filter_values have ignore_missing validator
    # so using the filtered schema should be fine here.
    s = default_create_resource_view_schema_filtered()
    s.update(default_update_resource_view_schema_changes())
    return up_func(
        cast(Context, dict(
            context,
            schema=cast(Schema, dict(
                s,
                title_fr=list(s['title']),
                description_fr=list(s['description']),
            )),
        )),
        data_dict
    )


@contextmanager
def datastore_create_temp_app_context_table(context: Context,
                                            drop_on_commit: Optional[bool] = True,
                                            org_name: Optional[str] = None):
    """
    Context manager for wrapping DataStore transactions with
    a temporary application context table.

    The table is used to pass the current username, sysadmin
    state, and org names/abbreviations to our triggers for marking modified rows.

    Other contextual flags and values may be passed via the CKAN app context in
    a more dynamic way.
    """
    # __enter__ of context manager

    if 'user' not in context:
        yield  # yield here, e.g. return None
    else:
        from ckanext.datastore.backend.postgres import literal_string
        username = context['user']
        contextual_flags = context.get('datastore_app_context_flags', [])
        if not isinstance(contextual_flags, list):
            contextual_flags = []  # prevent any database errors
        context['connection'].execute('''
            CREATE TEMP TABLE IF NOT EXISTS datastore_app_context (
                username text NOT NULL,
                sysadmin boolean NOT NULL,
                flags text[] NOT NULL,
                org_name text
                ){drop_statement};
            INSERT INTO datastore_app_context VALUES (
                {username}, {sysadmin}, ARRAY[{flag_values}]::text[], {org_name}
                );
            '''.format(
                drop_statement=' ON COMMIT DROP' if drop_on_commit else '',
                username=literal_string(username),
                sysadmin='TRUE' if is_sysadmin(username) else 'FALSE',
                flag_values=', '.join(literal_string(_f) for _f in contextual_flags),
                org_name=literal_string(org_name) if org_name else 'NULL',
            ))
        yield

    # __exit__ of context manager

    if 'user' in context and not drop_on_commit:
        context['connection'].execute('''DROP TABLE datastore_app_context;''')


def canada_guess_mimetype(context: Context, data_dict: DataDict) -> str:
    """
    Returns mimetype based on url, similar to the Core code,
    but will respect the Schema and choice replacements such
    as ["jpg", "jpeg"] and returns value JPG.
    """
    url = data_dict.pop('url', None)
    mimetype, _encoding = mimetypes.guess_type(url)

    if not mimetype or mimetype in MIMETYPES_AS_DOMAINS:
        # if we cannot guess the mimetype, check if it is an actual web address
        # and we can set the mimetype to text/html. Uploaded files
        # have only the filename as url, so check scheme to determine if it's
        # an actual web address.
        parsed = urlparse(url)
        if parsed.scheme:
            mimetype = 'text/html'

    if mimetype:
        # run mimetype through core helper to clean format, then
        # check replacements in the scheming choices.
        mimetype = h.unified_resource_format(mimetype)
        preset_field = scheming_get_preset('canada_resource_format')
        fmt_choices = []
        if preset_field and 'choices' in preset_field:
            fmt_choices = preset_field['choices']
        for f in fmt_choices:
            if 'mimetype' in f and mimetype == f['mimetype']:
                # core unified_resource_format may not have all of our
                # scheming mimetype choices.
                mimetype = f['value']
            if 'replaces' in f:
                for r in f['replaces']:
                    if mimetype.lower() == r.lower():
                        mimetype = f['value']

    if not mimetype:
        # raise the ValidationError here so that the
        # front-end and back-end will have it.
        raise ValidationError(cast(ErrorDict, {
            'format': _('Could not determine a resource '
                        'format. Please supply a format.')}))

    return mimetype


@chained_action
@side_effect_free
def canada_resource_view_show(up_func: Action,
                              context: Context,
                              data_dict: DataDict) -> ChainedAction:
    """
    Return the metadata of a resource_view.

    :param id: the id of the resource_view
    :type id: string

    :rtype: dictionary

    Canada Fork: extends the resource_view_show action method
    to prevent showing datatable_views for invalid and inactive Resources

    We need this method to 404 the resource_view page
    (e.g. viewing in full screen)

    If a user is logged in, we want them to be able
    to see and edit the datatables_view views still.
    We will just add a key to the view dict to be used
    within templates for visuals.
    """
    view_dict = up_func(context, data_dict)
    if not asbool(config.get('ckanext.canada.disable_failed_ds_views', False)):
        return view_dict
    if view_dict.get('view_type') == 'datatables_view':
        # at this point, the core function has been called,
        # calling resource_view_show etc.
        # so we can assume that the Resource and View exists here,
        # and that `resource_id` is in view_dict
        resource = model.Resource.get(view_dict.get('resource_id'))
        url_type = getattr(resource, 'url_type', None)
        if url_type in h.datastore_rw_resource_url_types():
            # we don't want to disable views for TableDesigner or Recombinant
            # as those won't have validation reports.
            return view_dict
        res_extras = getattr(resource, 'extras', {})
        site_user = get_action('get_site_user')({'ignore_auth': True}, {})['name']
        is_system_process = False
        if has_request_context():
            try:
                current_user = g.user
            except (TypeError, AttributeError):
                current_user = None
        else:
            current_user = None
            is_system_process = True

        if (
          not res_extras.get('datastore_active', False) or
          res_extras.get('validation_status') != 'success'):
            # if the Resource is not active in the DataStore or has not
            # passed validation, we do not want to show its datatables_view views

            if not is_system_process and not current_user:
                # only raise if a user is not logged in
                raise ObjectNotFound

            if not is_system_process and current_user != site_user:
                # only add key/value if not system process
                view_dict['canada_disabled_view'] = True

    return view_dict


@chained_action
@side_effect_free
def canada_resource_view_list(up_func: Action,
                              context: Context,
                              data_dict: DataDict) -> List[Dict[str, Any]]:
    """
    Return the list of resource views for a particular resource.

    :param id: the id of the resource
    :type id: string

    :rtype: list of dictionaries.

    Canada Fork: extends the resource_view_list action method
    to prevent showing datatable_views for invalid and inactive Resources

    This will delete any datatables_view from the list of views.

    If a user is logged in, we want them to be able
    to see and edit the datatables_view views still.
    We will just add a key to the view dict to be used
    within templates for visuals.
    """
    view_list = up_func(context, data_dict)
    if not asbool(config.get('ckanext.canada.disable_failed_ds_views', False)):
        return view_list
    # at this point, the core function has been called, calling resource_show etc.
    # so we can assume that the Resource exists here, and that `id` is in data_dict
    if not data_dict.get('id') or not isinstance(data_dict.get('id'), str):
        return view_list
    # type_ignore_reason: checking str existance
    resource = model.Resource.get(data_dict.get('id'))  # type: ignore
    url_type = getattr(resource, 'url_type', None)
    if url_type in h.datastore_rw_resource_url_types():
        # we don't want to disable views for TableDesigner or Recombinant
        # as those won't have validation reports.
        return view_list
    res_extras = getattr(resource, 'extras', {})
    site_user = get_action('get_site_user')({'ignore_auth': True}, {})['name']
    is_system_process = False
    if has_request_context():
        try:
            current_user = g.user
        except (TypeError, AttributeError):
            current_user = None
    else:
        current_user = None
        is_system_process = True
    disabled_views_indexes = []
    for i, view_dict in enumerate(view_list):

        if (
          view_dict.get('view_type') == 'datatables_view' and
          (not res_extras.get('datastore_active', False) or
           res_extras.get('validation_status') != 'success')):
            # if the Resource is not active in the DataStore or has not
            # passed validation, we do not want to show its datatables_view views

            if not is_system_process and not current_user:
                # only remove from the list if a user is not logged in
                disabled_views_indexes.append(i)
                continue

            if not is_system_process and current_user != site_user:
                # only add key/value if not system process
                view_list[i]['canada_disabled_view'] = True
    return [v for i, v in enumerate(view_list) if i not in disabled_views_indexes]


@chained_action
def canada_job_list(up_func: Action, context: Context,
                    data_dict: DataDict) -> ChainedAction:
    """List enqueued background jobs.

    :param list queues: Queues to list jobs from. If not given then the
        jobs from all queues are listed.

    :param int limit: Number to limit the list of jobs by.

    :param bool ids_only: Whether to return only a list if job IDs or not.

    :returns: The currently enqueued background jobs.
    :rtype: list

    Will return the list in the way that RQ workers will execute the jobs.
    Thus the left most non-empty queue will be emptied firts
    before the next right non-empty one.

    Canada Fork: fetches some more information from the backend Redis
    and parses it and maps it into some more dict entries to be
    used in the custom Job Queue view method and template.
    """
    job_list = up_func(context, data_dict)

    for job in job_list:
        job_args = None
        job_kwargs = None
        try:
            job_obj = Job.fetch(job.get('id'))
            if job_obj.args:
                job_args = job_obj.args[0]
            if job_obj.kwargs:
                job_kwargs = job_obj.kwargs
        except (NoSuchJobError, KeyError):
            continue

        job_title = _(job.get('title', 'Unknown Job'))
        rid = None
        gid = None

        if job_obj.func_name in JOB_MAPPING:
            if job_args:
                rid = JOB_MAPPING[job_obj.func_name]['rid'](job_args)
            if job_kwargs:
                gid = JOB_MAPPING[job_obj.func_name]['gid'](job_kwargs)
            icon = JOB_MAPPING[job_obj.func_name]['icon']
        else:
            job_title = _('Unknown Job')
            icon = 'fa-circle-notch'

        job_info = {}
        if (
          not job_kwargs and
          job_obj.func_name == 'ckan.lib.search.jobs.reindex_packages'):
            job_info = {'name': _('Entire Site')}
        if rid or gid:
            current_user = get_action('get_site_user')(
                {'ignore_auth': True}, {})['name']
            if has_request_context():
                try:
                    current_user = g.user
                except (TypeError, AttributeError):
                    pass
            if rid:
                try:
                    resource = get_action('resource_show')(
                        {'user': current_user}, {'id': rid})
                except (ObjectNotFound, NotAuthorized):
                    continue
                job_info = {
                    'name_translated': resource.get('name_translated'),
                    'resource_id': rid,
                    'url': h.url_for('dataset_resource.read',
                                     id=resource.get('package_id'),
                                     resource_id=rid)}
            if gid:
                try:
                    group = get_action('organization_show')(
                        {'user': current_user}, {'id': gid})
                except (ObjectNotFound, NotAuthorized):
                    try:
                        group = get_action('group_show')(
                            {'user': current_user}, {'id': gid})
                    except (ObjectNotFound, NotAuthorized):
                        continue
                job_info = {'name_translated': group.get('title_translated', {}),
                            'name': group.get('title'),
                            'group_id': gid,
                            'url': h.url_for('%s.read' % group.get('type'),
                                             id=group.get('name'))}

        job['info'] = job_info
        job['type'] = job_title
        job['icon'] = icon
        job['status'] = job_obj.get_status()
        job['queue_name'] = job.get('queue', 'default')

    return job_list


@chained_action
def canada_datastore_run_triggers(up_func: Action,
                                  context: Context,
                                  data_dict: DataDict) -> ChainedAction:
    """
    Wraps datastore_run_triggers action in context manager for DS temp user table.
    """
    if 'connection' not in context:
        backend = DatastoreBackend.get_active_backend()
        # type_ignore_reason: incomplete typing
        context['connection'] = backend._get_write_engine().connect()  # type: ignore
    org_name = org_name_from_res_id(data_dict.get('resource_id'))
    with datastore_create_temp_app_context_table(context, drop_on_commit=False,
                                                 org_name=org_name):
        return up_func(context, data_dict)


@chained_action
@side_effect_free
def canada_datastore_search(up_func: Action,
                            context: Context,
                            data_dict: DataDict) -> ChainedAction:
    """
    Limit datastore search logic to prevent FTS searches for data
    over the maximum rows for FTS index.
    """
    schema = context.get('schema', datastore_search_schema())
    _data_dict, errors = validate(dict(data_dict), schema,
                                  cast(Context, dict(context)))
    if errors:
        raise ValidationError(errors)
    try:
        # get record count with limit=0
        ds_result = up_func(context, {'resource_id': _data_dict.get('resource_id'),
                                      'limit': 0})
    except (ObjectNotFound, ValidationError):
        return up_func(context, data_dict)
    try:
        res = get_action('resource_show')(
            cast(Context, dict(context)), {'id': _data_dict.get('resource_id')})
    except (ObjectNotFound, NotAuthorized):
        return up_func(context, data_dict)
    if not res.get('url_type') or res.get('url_type') == 'upload':
        # only limit FTS for links and uploads
        record_count = ds_result.get('total', 0)
        max_rows_for_fts = int(config.get('ckanext.canada.max_ds_fts_rows', 100000))
        if (_data_dict.get('full_text') or
            (_data_dict.get('q') and isinstance(_data_dict.get('q'), str))) and \
                record_count > max_rows_for_fts:
            raise ValidationError(_('Invalid request. Full text search is '
                                    'not supported for data with '
                                    'more than {} rows.').format(max_rows_for_fts))
    return up_func(context, data_dict)


@chained_action
def canada_user_update(up_func: Action,
                       context: Context,
                       data_dict: DataDict) -> ChainedAction:
    """
    Add new fields to the User schema.

    - default_dataset_visibility
    - opt_in_features__pd_datatables
    """
    # get user object as we need existing plugin_extras
    id = get_or_bust(data_dict, 'id')
    user_obj = model.User.get(id)
    if user_obj is None:
        raise ObjectNotFound('User was not found.')

    # fresh context copy
    context = cast(Context, dict(context, user_obj=user_obj))
    extras = context['user_obj'].plugin_extras or {}

    # get custom validators for custom fields
    bool_validator = get_validator('boolean_validator')
    one_of_validator = get_validator('one_of')
    ignore_missing_validator = get_validator('ignore_missing')
    ignore_not_sysadmin_validator = get_validator('ignore_not_sysadmin')

    # use passed data_dict values, defaulting to existing user settings,
    # then defaulting to our default values. This is done so the
    # ignore_missing and ignore_not_sysadmin validators can stop the chain.
    custom_data_dict = {
        'default_dataset_visibility': data_dict.get(
            'default_dataset_visibility', extras.get(
                'default_dataset_visibility', 'private')),
        'opt_in_features__pd_datatables': data_dict.get(
            'opt_in_features__pd_datatables', extras.get(
                'opt_in_features__pd_datatables', False))
    }
    schema = {
        'default_dataset_visibility': [
            ignore_missing_validator,
            # type_ignore_reason: incomplete typing
            one_of_validator(['private', 'public']),  # type: ignore
            ignore_not_sysadmin_validator,
        ],
        'opt_in_features__pd_datatables': [
            ignore_missing_validator,
            bool_validator,
        ]
    }
    # validate the custom fields
    data, errors = validate(custom_data_dict, schema, context)
    if errors:
        model.Session.rollback()
        raise ValidationError(errors)

    if 'default_dataset_visibility' not in data:
        # use existing or default value
        data['default_dataset_visibility'] = extras.get(
            'default_dataset_visibility', 'private')

    if 'opt_in_features__pd_datatables' not in data:
        # use existing or default value
        data['opt_in_features__pd_datatables'] = extras.get(
            'opt_in_features__pd_datatables', False)

    # always use current("before") extras to prevent arbitrary key/values
    data_dict['plugin_extras'] = extras

    # add our validated values to plugin_extras for core to save
    data_dict['plugin_extras']['default_dataset_visibility'] = \
        data['default_dataset_visibility']

    data_dict['plugin_extras']['opt_in_features__pd_datatables'] = \
        data['opt_in_features__pd_datatables']

    if 'schema' not in context:
        context['schema'] = default_update_user_schema()
    # remove ignore_not_sysadmin validator from plugin_extras
    context['schema']['plugin_extras'] = [get_validator('json_object')]
    user_dict = up_func(context, data_dict)
    extras = context['user_obj'].plugin_extras or {}

    user_dict['default_dataset_visibility'] = extras.get(
        'default_dataset_visibility', 'private')
    user_dict['opt_in_features__pd_datatables'] = extras.get(
        'opt_in_features__pd_datatables', False)

    return user_dict


@chained_action
@side_effect_free
def canada_user_show(up_func: Action,
                     context: Context,
                     data_dict: DataDict) -> ChainedAction:
    """
    Return new fields in the User dictionary.

    - default_dataset_visibility
    - opt_in_features__pd_datatables
    """
    user_dict = up_func(context, data_dict)
    extras = context['user_obj'].plugin_extras or {}
    user_dict['default_dataset_visibility'] = extras.get(
        'default_dataset_visibility', 'private')
    user_dict['opt_in_features__pd_datatables'] = extras.get(
        'opt_in_features__pd_datatables', False)
    return user_dict


@chained_action
@side_effect_free
def canada_package_search(up_func: Action,
                          context: Context,
                          data_dict: DataDict) -> ChainedAction:
    """
    Pass the username from the context into a data_dict extra key
    to be used in the IPackageController::before_dataset_search
    """
    if 'extras' not in data_dict:
        data_dict['extras'] = {}
    data_dict['extras']['__CONTEXTUAL_USER__'] = context.get('user')
    data_dict['extras']['__CONTEXTUAL_IGNORE_AUTH__'] = context.get(
        'ignore_auth', False)
    return up_func(context, data_dict)
