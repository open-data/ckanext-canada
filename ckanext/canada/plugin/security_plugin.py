from typing import Any, Dict, List, Tuple, Optional
from ckan.types import Context, Validator, CKANApp, Schema
from ckan.common import CKANConfig

import random
import string
from flask import has_request_context
from flask_wtf.csrf import CSRFError

import ckan.plugins as p
from ckan.config.middleware.flask_app import csrf

from ckanext.datatablesview.blueprint import datatablesview
from ckanext.security.plugin import CkanSecurityPlugin
from ckanext.canada import validators
from ckanext.canada.request_validation import validate_request_parameters


class CanadaSecurityPlugin(CkanSecurityPlugin):
    """
    Plugin for extra security
    """
    p.implements(p.IResourceController, inherit=True)
    p.implements(p.IValidators, inherit=True)
    p.implements(p.IConfigurer)
    p.implements(p.IMiddleware, inherit=True)
    p.implements(p.IApiToken, inherit=True)

    # IConfigurer
    def update_config(self, config: 'CKANConfig'):
        super(CanadaSecurityPlugin, self).update_config(config)
        # Disable auth settings
        config['ckan.auth.anon_create_dataset'] = False
        config['ckan.auth.create_unowned_dataset'] = False
        config['ckan.auth.create_dataset_if_not_in_organization'] = False
        config['ckan.auth.user_create_groups'] = False
        config['ckan.auth.user_create_organizations'] = False
        config['ckan.auth.create_user_via_api'] = config.get(
            'ckan.auth.create_user_via_api', False)  # allow setting in INI file
        # Enable auth settings
        config['ckan.auth.user_delete_groups'] = True
        config['ckan.auth.user_delete_organizations'] = True
        # NOTE: user register page for Registry is controlled by"
        #           - IP Intranet list
        #           - NGINX redirects
        config['ckan.auth.create_user_via_web'] = True
        # Set auth settings
        config['ckan.auth.roles_that_cascade_to_sub_groups'] = ['admin']

        csrf.exempt(datatablesview)

    # IResourceController
    def before_create(self, context: Context, resource: Dict[str, Any]):
        """
        Override before_create from CkanSecurityPlugin.
        Want to use the methods in scheming instead of before_create.
        """

    def before_update(self, context: Context,
                      current: Dict[str, Any], resource: Dict[str, Any]):
        """
        Override before_update from CkanSecurityPlugin.
        Want to use the methods in scheming instead of before_update.
        """

    def before_resource_create(self, context: Context, resource: Dict[str, Any]):
        """
        Override before_resource_create from CkanSecurityPlugin.
        Want to use the methods in scheming instead of before_resource_create.
        """

    def before_resource_update(self, context: Context,
                               current: Dict[str, Any], resource: Dict[str, Any]):
        """
        Override before_resource_update from CkanSecurityPlugin.
        Want to use the methods in scheming instead of before_resource_update.
        """

    # IValidators
    def get_validators(self) -> Dict[str, Validator]:
        validators_dict = super(CanadaSecurityPlugin, self).get_validators() or {}
        return dict(
            validators_dict,
            canada_security_upload_type=validators.canada_security_upload_type,
            canada_security_upload_presence=validators.canada_security_upload_presence,
            canada_api_token_name_validator=validators.canada_api_token_name_validator,
        )

    # IMiddleware
    def make_middleware(self, app: CKANApp, config: 'CKANConfig') -> CKANApp:
        return CSPNonceMiddleware(
            app, config, getattr(app, 'original_flask_app', None))

    # IAuthenticator
    def abort(self, status_code: int, detail: str,
              headers: Optional[Dict[str, Any]],
              comment: Optional[str]) -> Tuple[
                  int, str, Optional[Dict[str, Any]], Optional[str]]:
        """
        All 403 status should be made into 404s for non-logged in users.
        """
        if has_request_context() and p.toolkit.g.user:
            return (status_code, detail, headers, comment)
        if status_code == 403:
            return (404, detail, headers, comment)
        return (status_code, detail, headers, comment)

    # IApiToken
    def create_api_token_schema(self, schema: Schema) -> Schema:
        api_token_name_validator = p.toolkit.get_validator(
            'canada_api_token_name_validator')
        # type_ignore_reason: incomplete typing
        schema['name'].append(api_token_name_validator)  # type: ignore
        return schema


class CSPNonceMiddleware(object):
    def __init__(self, app: Any, config: 'CKANConfig',
                 flask_app: Optional[Any] = None):
        self.original_flask_app = flask_app or app
        self.config = config
        self.app = app
        if hasattr(self.original_flask_app, 'before_request'):
            self.original_flask_app.before_request(validate_request_parameters)
            self.original_flask_app.register_error_handler(
                CSRFError, self._session_expired)

    def _session_expired(self, error: CSRFError) -> Any:
        # don't leak "The CSRF session token is missing" etc.
        p.toolkit.h.flash_error(
            p.toolkit._('Your session has expired. Please try again.'))
        return p.toolkit.redirect_to('user.login')

    def __call__(self, environ: Any, start_response: Any) -> Any:
        csp_nonce = ''.join(random.choices(
                string.ascii_letters + string.digits, k=22))
        environ['CSP_NONCE'] = csp_nonce
        csp_header = [
            ('Content-Security-Policy',
             self.config['ckanext.canada.content_security_policy'].replace(
                 '[[NONCE]]', csp_nonce))]
        # COEP is report-only: CDTS, GTM and Adobe assets don't send CORP
        cross_origin_headers = [
            ('Cross-Origin-Opener-Policy', 'same-origin'),
            ('Cross-Origin-Resource-Policy', 'cross-origin'),
            ('Cross-Origin-Embedder-Policy-Report-Only', 'require-corp')]

        def _start_response(status: str,
                            response_headers: List[Tuple[str, str]],
                            exc_info: Optional[Any] = None):
            response_headers = response_headers + cross_origin_headers
            return start_response(
                status,
                response_headers if self.config[
                    'ckanext.canada.disable_content_security_policy']
                else response_headers + csp_header,
                exc_info)

        return self.app(environ, _start_response)
