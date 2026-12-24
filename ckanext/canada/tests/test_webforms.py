# -*- coding: UTF-8 -*-
from ckanext.canada.tests import (
    CanadaTestBase,
    mock_is_registry_domain,
    get_test_domains
)
import pytest
import mock
from io import BytesIO
from openpyxl.workbook import Workbook  # noqa: F401
from ckan.plugins.toolkit import h
from ckanapi import (
    LocalCKAN,
    ValidationError
)

from ckan.tests.helpers import CKANResponse  # noqa: F401
from ckan.model.types import make_uuid

from ckanext.canada.tests.factories import (
    CanadaOrganization as Organization,
    CanadaUser as User,
    CanadaAPIToken as APIToken,
    CanadaSysadminWithToken as Sysadmin
)
from ckanext.canada.tests.helpers import (
    MockFlashMessages,
    get_relative_offset_from_response
)

from ckanext.recombinant.tables import get_chromo
from ckanext.recombinant.read_excel import read_excel
from ckanext.recombinant.write_excel import (
    excel_template,
    fill_cell,
    DATA_FIRST_ROW,
    DATA_FIRST_COL_NUM
)

flashes = MockFlashMessages()


@pytest.mark.usefixtures('with_request_context')
class TestPackageWebForms(CanadaTestBase):
    @classmethod
    def setup_class(self):
        """Method is called at class level once the class is instatiated.
        Setup any state specific to the execution of the given class.
        """
        super(TestPackageWebForms, self).setup_class()

        test_domain_map = get_test_domains()
        self.sysadmin = Sysadmin()
        editor = User()
        self.extra_environ_tester = {'Authorization': self.sysadmin['token'],
                                     'HTTP_HOST': test_domain_map['registry']['en']}
        self.environ_overrides_tester = {'REMOTE_USER': self.sysadmin['name'].encode('ascii')}
        self.extra_environ_editor = {'Authorization': editor['token'],
                                     'HTTP_HOST': test_domain_map['registry']['en']}
        self.environ_overrides_editor = {'REMOTE_USER': editor['name'].encode('ascii')}
        self.org = Organization(users=[{
            'name': self.sysadmin['name'],
            'capacity': 'admin'},
            {'name': editor['name'],
             'capacity': 'editor'},])

    @mock.patch.object(h, 'flash_success', flashes.mock_flash)
    @mock.patch.object(h, 'get_flashed_messages', flashes.mock_get_flashed_messages)
    @mock.patch.object(h, 'is_registry_domain', mock_is_registry_domain)
    # @pytest.mark.skip(reason='TODO: finalize shceming pages form layouts')
    def test_new_dataset_required_fields(self, app):
        dataset_id = 'f3e4adb9-6e32-4cb4-bf68-1eab9d1288f5'

        offset = h.url_for('dataset.new')
        response = app.get(offset, extra_environ=self.extra_environ_tester,
                           environ_overrides=self.environ_overrides_tester,
                           follow_redirects=False)  # no need for redirects

        assert 'Create Dataset' in response.body
        assert 'Before you can create a dataset you need to create an organization' not in response.body

        response = app.post(offset,
                            data=self._filled_dataset_form(dataset_id),
                            extra_environ=self.extra_environ_tester,
                            environ_overrides=self.environ_overrides_tester,
                            follow_redirects=False)  # no need for redirects

        offset, _host = get_relative_offset_from_response(response)
        response = app.get(offset, extra_environ=self.extra_environ_tester,
                           environ_overrides=self.environ_overrides_tester,
                           follow_redirects=False)  # no need for redirects

        assert 'Add data to the dataset' in response.body

        response = app.post(offset,
                            data=self._filled_resource_form(dataset_id),
                            extra_environ=self.extra_environ_tester,
                            environ_overrides=self.environ_overrides_tester,
                            follow_redirects=False)  # no need for redirects

        offset, _host = get_relative_offset_from_response(response)
        response = app.get(offset, extra_environ=self.extra_environ_tester,
                           environ_overrides=self.environ_overrides_tester,
                           follow_redirects=False)  # no need for redirects

        assert 'Resource added' in response.body

        # test editor user
        dataset_id = make_uuid()

        offset = h.url_for('dataset.new')
        response = app.get(offset, extra_environ=self.extra_environ_editor,
                           environ_overrides=self.environ_overrides_editor)

        assert 'Create Dataset' in response.body
        assert 'Before you can create a dataset you need to create an organization' not in response.body

        response = app.post(offset,
                            data=self._filled_dataset_form(dataset_id),
                            extra_environ=self.extra_environ_editor,
                            environ_overrides=self.environ_overrides_editor,
                            follow_redirects=False)

        offset, _host = get_relative_offset_from_response(response)
        response = app.get(offset, extra_environ=self.extra_environ_editor,
                           environ_overrides=self.environ_overrides_editor)

        assert 'Add data to the dataset' in response.body

        response = app.post(offset,
                            data=self._filled_resource_form(dataset_id),
                            extra_environ=self.extra_environ_editor,
                            environ_overrides=self.environ_overrides_editor,
                            follow_redirects=False)

        offset, _host = get_relative_offset_from_response(response)
        response = app.get(offset, extra_environ=self.extra_environ_editor,
                           environ_overrides=self.environ_overrides_editor)

        assert 'Resource added' in response.body

    @mock.patch.object(h, 'is_registry_domain', mock_is_registry_domain)
    # @pytest.mark.skip(reason='TODO: finalize shceming pages form layouts')
    def test_new_dataset_missing_fields(self, app):
        dataset_id = 'f3e4adb9-6e32-4cb4-bf68-1eab9d1288f4'

        offset = h.url_for('dataset.new')
        response = app.get(offset, extra_environ=self.extra_environ_tester,
                           environ_overrides=self.environ_overrides_tester,
                           follow_redirects=False)  # no need for redirects

        assert 'Create Dataset' in response.body
        assert 'Before you can create a dataset you need to create an organization' not in response.body

        incomplete_dataset_form = {
            'id': dataset_id,
            'save': '',
            '_ckan_phase': '1',
        }
        response = app.post(offset,
                            data=incomplete_dataset_form,
                            extra_environ=self.extra_environ_tester,
                            environ_overrides=self.environ_overrides_tester,
                            follow_redirects=True)  # expecting redirect

        assert 'Errors in form' in response.body
        assert 'Title (French):' in response.body
        assert 'Publisher - Current Organization Name:' in response.body
        assert 'Subject:' in response.body
        assert 'Title (English):' in response.body
        assert 'Description (English):' in response.body
        assert 'Description (French):' in response.body
        assert 'Keywords (English):' in response.body
        assert 'Keywords (French):' in response.body
        assert 'Date Published:' in response.body
        assert 'Frequency:' in response.body
        assert 'Approval:' in response.body
        assert 'Date Published:' in response.body
        assert 'Ready to Publish:' in response.body

        response = app.post(offset,
                            data=self._filled_dataset_form(dataset_id),
                            extra_environ=self.extra_environ_tester,
                            environ_overrides=self.environ_overrides_tester,
                            follow_redirects=False)  # catch redirect

        offset, _host = get_relative_offset_from_response(response)
        response = app.get(offset, extra_environ=self.extra_environ_tester,
                           environ_overrides=self.environ_overrides_tester,
                           follow_redirects=False)  # no need for redirects

        assert 'Add data to the dataset' in response.body

        incomplete_resource_form = {
            'id': '',
            'package_id': dataset_id,
            'url': 'somewhere',
            'save': 'go-dataset-complete',
        }
        response = app.post(offset,
                            data=incomplete_resource_form,
                            extra_environ=self.extra_environ_tester,
                            environ_overrides=self.environ_overrides_tester,
                            follow_redirects=False)  # expecting redirect

        assert 'Errors in form' in response.body
        assert 'Title (English):' in response.body
        assert 'Title (French):' in response.body
        assert 'Resource Type:' in response.body

    def _filled_dataset_form(self, dataset_id):
        return {
            'id': dataset_id,
            'owner_org': self.org['id'],
            'collection': 'primary',
            'title_translated-en': 'english title',
            'title_translated-fr': 'french title',
            'notes_translated-en': 'english description',
            'notes_translated-fr': 'french description',
            'subject': 'arts_music_literature',
            'keywords-en': 'english keywords',
            'keywords-fr': 'french keywords',
            'date_published': '2000-01-01',
            'ready_to_publish': 'false',
            'frequency': 'as_needed',
            'jurisdiction': 'federal',
            'license_id': 'ca-ogl-lgo',
            'restrictions': 'unrestricted',
            'imso_approval': 'true',
            'save': '',
            '_ckan_phase': '1',
        }

    def _filled_resource_form(self, dataset_id):
        return {
            'id': '',
            'package_id': dataset_id,
            'name_translated-en': 'english resource name',
            'name_translated-fr': 'french resource name',
            'resource_type': 'dataset',
            'url': 'somewhere',
            'format': 'CSV',
            'language': 'en',
            'save': 'go-dataset-complete'
        }


@pytest.mark.usefixtures('with_request_context')
@pytest.mark.ckan_config("ckanext.canada.suppress_user_emails", True)
class TestNewUserWebForms(CanadaTestBase):
    @classmethod
    def setup_class(self):
        """Method is called at class level once the class is instatiated.
        Setup any state specific to the execution of the given class.
        """
        super(TestNewUserWebForms, self).setup_class()

        test_domain_map = get_test_domains()
        self.extra_environ_tester = {'Authorization': str(u""),
                                     'HTTP_HOST': test_domain_map['registry']['en']}
        self.environ_overrides_tester = {'REMOTE_USER': str(u"")}
        self.org = Organization()

    @mock.patch.object(h, 'flash_notice', flashes.mock_flash)
    @mock.patch.object(h, 'get_flashed_messages', flashes.mock_get_flashed_messages)
    @mock.patch.object(h, 'is_registry_domain', mock_is_registry_domain)
    def test_new_user_required_fields(self, app):
        offset = h.url_for('user.register')
        response = app.get(offset, extra_environ=self.extra_environ_tester,
                           environ_overrides=self.environ_overrides_tester,
                           follow_redirects=False)  # no need for redirects

        assert 'Request an Account' in response.body

        response = app.post(offset,
                            data=self._filled_new_user_form(),
                            extra_environ=self.extra_environ_tester,
                            environ_overrides=self.environ_overrides_tester,
                            follow_redirects=False)  # catch redirect

        lc = LocalCKAN()
        new_user = lc.action.user_show(name='newusername')
        api_token = APIToken(user=new_user['id'])
        new_user['token'] = api_token['token']
        _extra_environ_tester = {'Authorization': new_user['token'],
                                 'HTTP_HOST': self.extra_environ_tester['HTTP_HOST']}
        _environ_overrides_tester = {'REMOTE_USER': new_user['name'].encode('ascii')}

        offset, _host = get_relative_offset_from_response(response)
        response = app.get(offset, extra_environ=_extra_environ_tester,
                           environ_overrides=_environ_overrides_tester,
                           follow_redirects=True)  # expecting redirect

        assert 'Account Created' in response.body
        assert 'Thank you for creating your account for the Open Government registry' in response.body

    @mock.patch.object(h, 'is_registry_domain', mock_is_registry_domain)
    def test_new_user_missing_fields(self, app):
        offset = h.url_for('user.register')
        response = app.get(offset, extra_environ=self.extra_environ_tester,
                           environ_overrides=self.environ_overrides_tester,
                           follow_redirects=False)  # no need for redirects

        assert 'Request an Account' in response.body

        incomplete_new_user_form = {
            'phoneno': '1234567890',
            'password1': '',
            'password2': '',
            'save': ''
        }
        response = app.post(offset,
                            data=incomplete_new_user_form,
                            extra_environ=self.extra_environ_tester,
                            environ_overrides=self.environ_overrides_tester,
                            follow_redirects=False)  # no need for redirects

        assert 'The form contains invalid entries' in response.body
        assert 'Name: Missing value' in response.body
        assert 'Email: Missing value' in response.body
        assert 'Password: Please enter both passwords' in response.body

    def _filled_new_user_form(self, csrf_token=None):
        return {
            'name': 'newusername',
            'fullname': 'New User',
            'email': 'newuser@example.com',
            'department': self.org['id'],
            'phoneno': '1234567890',
            'password1': 'iptkH6kuctURRQadDBM0',  # security extension required good passphrase/password
            'password2': 'iptkH6kuctURRQadDBM0',  # security extension required good passphrase/password
            'save': '',
        }


@pytest.mark.usefixtures('with_request_context')
class TestRecombinantWebForms(CanadaTestBase):
    @classmethod
    def setup_class(self):
        """Method is called at class level once the class is instatiated.
        Setup any state specific to the execution of the given class.
        """
        super(TestRecombinantWebForms, self).setup_class()
        test_domain_map = get_test_domains()

        member = User()
        editor = User()
        sysadmin = Sysadmin()
        self.extra_environ_member = {'Authorization': member['token'],
                                     'HTTP_HOST': test_domain_map['registry']['en']}
        self.environ_overrides_member = {'REMOTE_USER': member['name'].encode('ascii')}
        self.extra_environ_editor = {'Authorization': editor['token'],
                                     'HTTP_HOST': test_domain_map['registry']['en']}
        self.environ_overrides_editor = {'REMOTE_USER': editor['name'].encode('ascii')}
        self.extra_environ_system = {'Authorization': sysadmin['token'],
                                     'HTTP_HOST': test_domain_map['registry']['en']}
        self.environ_overrides_system = {'REMOTE_USER': sysadmin['name'].encode('ascii')}
        self.org = Organization(users=[{
            'name': member['name'],
            'capacity': 'member'},
            {'name': editor['name'],
             'capacity': 'editor'},
            {'name': sysadmin['name'],
             'capacity': 'admin'}],
            ati_email='test@example.com')
        self.pd_type = 'ati'
        self.nil_type = 'ati-nil'
        self.sheet_names = [self.pd_type, self.nil_type]
        self.chromo = get_chromo(self.pd_type)
        self.nil_chromo = get_chromo(self.nil_type)
        self.fields = self.chromo['fields']
        self.nil_fields = self.nil_chromo['fields']
        self.example_record = self.chromo['examples']['record'].copy()
        self.example_nil_record = self.nil_chromo['examples']['record'].copy()

    @classmethod
    def teardown_method(self, method):
        """Method is called at class level after EACH test methods of the class are called.
        Remove any state specific to the execution of the given class methods.
        """
        super(TestRecombinantWebForms, self).teardown_method(method)

        self.example_record = self.chromo['examples']['record'].copy()
        self.example_nil_record = self.nil_chromo['examples']['record'].copy()
        lc = LocalCKAN()
        try:
            rval = lc.action.recombinant_show(dataset_type=self.pd_type,
                                              owner_org=self.org['name'])
            lc.action.datastore_records_delete(resource_id=rval['resources'][0]['id'],
                                               force=True,
                                               filters={})
            lc.action.datastore_records_delete(resource_id=rval['resources'][1]['id'],
                                               force=True,
                                               filters={})
        except Exception:
            pass

    def _lc_init_pd(self, org=None):
        lc = LocalCKAN()
        org = org if org else self.org
        try:
            lc.action.recombinant_create(dataset_type=self.pd_type, owner_org=org['name'])
        except ValidationError:
            pass

    def _lc_create_pd_record(self, org=None, is_nil=False, return_field='name', record=None):
        lc = LocalCKAN()
        org = org if org else self.org
        self._lc_init_pd(org=org)
        rval = lc.action.recombinant_show(dataset_type=self.pd_type, owner_org=org['name'])
        resource_id = rval['resources'][1]['id'] if is_nil else rval['resources'][0]['id']
        if not record:
            record = self.example_nil_record.copy() if is_nil else self.example_record.copy()
        lc.action.datastore_upsert(resource_id=resource_id, records=[record])
        if return_field == '_id':
            filters = {}
            _chromo = self.nil_chromo if is_nil else self.chromo
            for f in _chromo['datastore_primary_key']:
                filters[f] = record[f]
            result = lc.action.datastore_search(resource_id=resource_id, filters=filters)
            assert result['records']
            assert '_id' in result['records'][0]
            return result['records'][0]['_id']
        return rval['resources'][1][return_field] if is_nil else rval['resources'][0][return_field]

    def _lc_pd_template(self, org=None):
        org = org if org else self.org
        self._lc_create_pd_record(org=org)
        self._lc_create_pd_record(org=org, is_nil=True)
        return excel_template(dataset_type=self.pd_type, org=org)

    @mock.patch.object(h, 'is_registry_domain', mock_is_registry_domain)
    def test_member_cannot_init_pd(self, app):
        offset = h.url_for('recombinant.preview_table',
                           resource_name=self.pd_type,
                           owner_org=self.org['name'])
        response = app.get(offset, extra_environ=self.extra_environ_member,
                           environ_overrides=self.environ_overrides_member,
                           follow_redirects=False)  # no need for redirects

        assert 'Create and update records' in response.body

        create_pd_form = {
            'create': ''
        }
        response = app.post(offset,
                            data=create_pd_form,
                            extra_environ=self.extra_environ_member,
                            environ_overrides=self.environ_overrides_member,
                            status=403,
                            follow_redirects=True)  # expecting redirect

        assert 'not authorized to add dataset' in response.body or \
               'not authorized to create packages' in response.body

    @mock.patch.object(h, 'is_registry_domain', mock_is_registry_domain)
    def test_editor_can_init_pd(self, app):
        offset = h.url_for('recombinant.preview_table',
                           resource_name=self.pd_type,
                           owner_org=self.org['name'])
        response = app.get(offset, extra_environ=self.extra_environ_editor,
                           environ_overrides=self.environ_overrides_editor,
                           follow_redirects=False)  # no need for redirects

        assert 'Create and update records' in response.body

        create_pd_form = {
            'create': ''
        }
        response = app.post(offset,
                            data=create_pd_form,
                            extra_environ=self.extra_environ_editor,
                            environ_overrides=self.environ_overrides_editor,
                            follow_redirects=False)  # catch redirect

        offset, _host = get_relative_offset_from_response(response)
        response = app.get(offset, extra_environ=self.extra_environ_editor,
                           environ_overrides=self.environ_overrides_editor,
                           follow_redirects=False)  # no need for redirects

        assert 'Create and update multiple records' in response.body

    @mock.patch.object(h, 'is_registry_domain', mock_is_registry_domain)
    def test_admin_can_init_pd(self, app):
        offset = h.url_for('recombinant.preview_table',
                           resource_name=self.pd_type,
                           owner_org=self.org['name'])
        response = app.get(offset, extra_environ=self.extra_environ_system,
                           environ_overrides=self.environ_overrides_system,
                           follow_redirects=False)  # no need for redirects

        assert 'Create and update records' in response.body

        create_pd_form = {
            'create': ''
        }
        response = app.post(offset,
                            data=create_pd_form,
                            extra_environ=self.extra_environ_system,
                            environ_overrides=self.environ_overrides_system,
                            follow_redirects=False)  # catch redirect

        offset, _host = get_relative_offset_from_response(response)
        response = app.get(offset, extra_environ=self.extra_environ_editor,
                           environ_overrides=self.environ_overrides_editor,
                           follow_redirects=False)  # no need for redirects

        assert 'Create and update multiple records' in response.body

    @mock.patch.object(h, 'is_registry_domain', mock_is_registry_domain)
    def test_ati_email_notice(self, app):
        no_ati_email_org = Organization(ati_email=None)
        self._lc_init_pd(org=no_ati_email_org)
        self._lc_init_pd()

        offset = h.url_for('recombinant.preview_table',
                           resource_name=self.pd_type,
                           owner_org=no_ati_email_org['name'])
        response = app.get(offset, extra_environ=self.extra_environ_system,
                           environ_overrides=self.environ_overrides_system,
                           follow_redirects=False)  # no need for redirects

        assert 'Your organization does not have an Access to Information email on file' in response.body

        offset = h.url_for('recombinant.preview_table',
                           resource_name=self.pd_type,
                           owner_org=self.org['name'])
        response = app.get(offset, extra_environ=self.extra_environ_system,
                           environ_overrides=self.environ_overrides_system,
                           follow_redirects=False)  # no need for redirects

        assert 'Your organization does not have an Access to Information email on file' not in response.body
        assert 'Informal Requests for ATI Records Previously Released are being sent to' in response.body

    @mock.patch.object(h, 'is_registry_domain', mock_is_registry_domain)
    def test_member_cannot_create_single_record(self, app):
        self._lc_init_pd()

        offset = h.url_for('recombinant.create_record',
                           resource_name=self.pd_type,
                           owner_org=self.org['name'])
        # members should not be able to acces create_pd_record endpoint
        response = app.get(offset, extra_environ=self.extra_environ_member,
                           environ_overrides=self.environ_overrides_member, status=403,
                           follow_redirects=False)  # no need for redirects

        assert 'Unauthorized to create a record for this resource' in response.body

        pd_record_form = self._filled_create_single_record_form()
        response = app.post(offset,
                            data=pd_record_form,
                            extra_environ=self.extra_environ_member,
                            environ_overrides=self.environ_overrides_member,
                            status=403,
                            follow_redirects=False)  # no need for redirects

        assert 'Unauthorized to create a record for this resource' in response.body

    @mock.patch.object(h, 'flash_notice', flashes.mock_flash)
    @mock.patch.object(h, 'get_flashed_messages', flashes.mock_get_flashed_messages)
    @mock.patch.object(h, 'is_registry_domain', mock_is_registry_domain)
    def test_editor_can_create_single_record(self, app):
        self._lc_init_pd()

        offset = h.url_for('recombinant.create_record',
                           resource_name=self.pd_type,
                           owner_org=self.org['name'])
        response = app.get(offset, extra_environ=self.extra_environ_editor,
                           environ_overrides=self.environ_overrides_editor,
                           follow_redirects=False)  # catch redirect

        assert 'Create Record' in response.body

        pd_record_form = self._filled_create_single_record_form()
        response = app.post(offset,
                            data=pd_record_form,
                            extra_environ=self.extra_environ_editor,
                            environ_overrides=self.environ_overrides_editor,
                            follow_redirects=True)  # expecting redirect

        assert 'Record created' in response.body

    @mock.patch.object(h, 'flash_notice', flashes.mock_flash)
    @mock.patch.object(h, 'get_flashed_messages', flashes.mock_get_flashed_messages)
    @mock.patch.object(h, 'is_registry_domain', mock_is_registry_domain)
    def test_admin_can_create_single_record(self, app):
        self._lc_init_pd()

        offset = h.url_for('recombinant.create_record',
                           resource_name=self.pd_type,
                           owner_org=self.org['name'])
        response = app.get(offset, extra_environ=self.extra_environ_system,
                           environ_overrides=self.environ_overrides_system,
                           follow_redirects=False)  # catch redirect

        assert 'Create Record' in response.body

        pd_record_form = self._filled_create_single_record_form()
        response = app.post(offset,
                            data=pd_record_form,
                            extra_environ=self.extra_environ_system,
                            environ_overrides=self.environ_overrides_system,
                            follow_redirects=True)  # expecting redirect

        assert 'Record created' in response.body

    @mock.patch.object(h, 'is_registry_domain', mock_is_registry_domain)
    def test_member_cannot_update_single_record(self, app):
        rcid = self._lc_create_pd_record(return_field='_id')

        offset = h.url_for('recombinant.update_record',
                           resource_name=self.pd_type,
                           owner_org=self.org['name'],
                           _id=rcid)
        # members should not be able to acces update_pd_record endpoint
        response = app.get(offset, extra_environ=self.extra_environ_member,
                           environ_overrides=self.environ_overrides_member,
                           status=403,
                           follow_redirects=False)  # no need for redirects

        assert 'Unauthorized to update a record for this resource' in response.body

        pd_record_form = self._filled_create_single_record_form()
        pd_record_form['summary_en'] = 'New Summary EN'
        pd_record_form['summary_fr'] = 'New Summary FR'
        response = app.post(offset,
                            data=pd_record_form,
                            extra_environ=self.extra_environ_member,
                            environ_overrides=self.environ_overrides_member,
                            status=403,
                            follow_redirects=False)  # no need for redirects

        assert 'Unauthorized to update a record for this resource' in response.body

    @mock.patch.object(h, 'flash_notice', flashes.mock_flash)
    @mock.patch.object(h, 'get_flashed_messages', flashes.mock_get_flashed_messages)
    @mock.patch.object(h, 'is_registry_domain', mock_is_registry_domain)
    def test_editor_can_update_single_record(self, app):
        rcid = self._lc_create_pd_record(return_field='_id')

        offset = h.url_for('recombinant.update_record',
                           resource_name=self.pd_type,
                           owner_org=self.org['name'],
                           _id=rcid)
        response = app.get(offset, extra_environ=self.extra_environ_editor,
                           environ_overrides=self.environ_overrides_editor,
                           follow_redirects=False)  # no need for redirects

        assert 'Update Record' in response.body

        pd_record_form = self._filled_create_single_record_form()
        pd_record_form['summary_en'] = 'New Summary EN'
        pd_record_form['summary_fr'] = 'New Summary FR'
        response = app.post(offset,
                            data=pd_record_form,
                            extra_environ=self.extra_environ_editor,
                            environ_overrides=self.environ_overrides_editor,
                            follow_redirects=True)  # expecting redirect

        assert 'Record {} updated'.format(self.example_record['request_number']) in response.body

    @mock.patch.object(h, 'flash_notice', flashes.mock_flash)
    @mock.patch.object(h, 'get_flashed_messages', flashes.mock_get_flashed_messages)
    @mock.patch.object(h, 'is_registry_domain', mock_is_registry_domain)
    def test_admin_can_update_single_record(self, app):
        rcid = self._lc_create_pd_record(return_field='_id')

        offset = h.url_for('recombinant.update_record',
                           resource_name=self.pd_type,
                           owner_org=self.org['name'],
                           _id=rcid)
        response = app.get(offset, extra_environ=self.extra_environ_system,
                           environ_overrides=self.environ_overrides_system,
                           follow_redirects=False)  # no need for redirects

        assert 'Update Record' in response.body

        pd_record_form = self._filled_create_single_record_form()
        pd_record_form['summary_en'] = 'New Summary EN'
        pd_record_form['summary_fr'] = 'New Summary FR'
        response = app.post(offset,
                            data=pd_record_form,
                            extra_environ=self.extra_environ_system,
                            environ_overrides=self.environ_overrides_system,
                            follow_redirects=True)  # expecting redirect

        assert 'Record {} updated'.format(self.example_record['request_number']) in response.body

    def _filled_create_single_record_form(self):
        return {
            'year': self.example_record['year'],
            'month': self.example_record['month'],
            'request_number': self.example_record['request_number'],
            'summary_en': self.example_record['summary_en'],
            'summary_fr': self.example_record['summary_fr'],
            'disposition': self.example_record['disposition'],
            'pages': self.example_record['pages'],
            'save': ''
        }

    @mock.patch.object(h, 'is_registry_domain', mock_is_registry_domain)
    def test_download_template(self, app):
        self._lc_create_pd_record()
        self._lc_create_pd_record(is_nil=True)

        offset = h.url_for('recombinant.template',
                           dataset_type=self.pd_type,
                           lang='en',
                           owner_org=self.org['name'])

        # members should be able to download template
        response = app.get(offset, extra_environ=self.extra_environ_member,
                           environ_overrides=self.environ_overrides_member,
                           follow_redirects=False)  # no need for redirects
        template_file = BytesIO()
        # use get_data instead of body to avoid decoding issues. This is a file, we want bytes.
        template_file.write(response.get_data(as_text=False))
        # produces: (sheet-name, org-name, column_names, data_rows_generator)
        #   note: data_rows_generator excludes the example row
        template_file = list(read_excel(template_file, expected_sheet_names=self.sheet_names))
        # pd workbook
        assert template_file[0][0] == self.pd_type  # check sheet name
        assert template_file[0][1] == self.org['name']  # check org name
        for f in self.fields:
            if f.get('import_template_include', True):  # only check fields included in template
                assert f['datastore_id'] in template_file[0][2]  # check each field id is in column names
        # nil workbook
        assert template_file[1][0] == self.nil_type  # check sheet name
        assert template_file[1][1] == self.org['name']  # check org name
        for f in self.nil_fields:
            if f.get('import_template_include', True):  # only check fields included in template
                assert f['datastore_id'] in template_file[1][2]  # check each field id is in column names

    @mock.patch.object(h, 'is_registry_domain', mock_is_registry_domain)
    def test_selected_download_template(self, app):
        resource_name = self._lc_create_pd_record()
        nil_resource_name = self._lc_create_pd_record(is_nil=True)

        offset = h.url_for('recombinant.template',
                           dataset_type=self.pd_type,
                           lang='en',
                           owner_org=self.org['name'])

        # members should be able to download template
        response = app.post(offset,
                            data={'resource_name': resource_name,
                                  'bulk-template': [self.example_record['request_number']]},
                            extra_environ=self.extra_environ_member,
                            environ_overrides=self.environ_overrides_member)
        template_file = BytesIO()
        # use get_data instead of body to avoid decoding issues. This is a file, we want bytes.
        template_file.write(response.get_data(as_text=False))
        # produces: (sheet-name, org-name, column_names, data_rows_generator)
        #   note: data_rows_generator excludes the example row
        template_file = list(read_excel(template_file, expected_sheet_names=self.sheet_names))
        # pd workbook
        assert template_file[0][0] == self.pd_type  # check sheet name
        assert template_file[0][1] == self.org['name']  # check org name
        for f in self.fields:
            if f.get('import_template_include', True):  # only check fields included in template
                assert f['datastore_id'] in template_file[0][2]  # check each field id is in column names
        for n, v in template_file[0][3]:
            assert n == DATA_FIRST_ROW
            assert int(v[0]) == int(self.example_record['year'])
            assert int(v[1]) == int(self.example_record['month'])
            assert v[2] == self.example_record['request_number']
            assert v[3] == self.example_record['summary_en']
            assert v[4] == self.example_record['summary_fr']
            assert v[5] == self.example_record['disposition'] or v[5] == 'DP: Disclosed in part'
            assert int(v[6]) == int(self.example_record['pages'])
            assert v[7] == self.example_record['comments_en']
            assert v[8] == self.example_record['comments_fr']
            break

        # members should be able to download template
        response = app.post(offset,
                            data={'resource_name': nil_resource_name,
                                  'bulk-template': [self.example_nil_record['year'], self.example_nil_record['month']]},
                            extra_environ=self.extra_environ_member,
                            environ_overrides=self.environ_overrides_member)
        template_file = BytesIO()
        # use get_data instead of body to avoid decoding issues. This is a file, we want bytes.
        template_file.write(response.get_data(as_text=False))
        # produces: (sheet-name, org-name, column_names, data_rows_generator)
        #   note: data_rows_generator excludes the example row
        template_file = list(read_excel(template_file, expected_sheet_names=self.sheet_names))
        # nil workbook
        assert template_file[1][0] == self.nil_type  # check sheet name
        assert template_file[1][1] == self.org['name']  # check org name
        for f in self.nil_fields:
            if f.get('import_template_include', True):  # only check fields included in template
                assert f['datastore_id'] in template_file[1][2]  # check each field id is in column names
        for n, v in template_file[1][3]:
            assert n == DATA_FIRST_ROW
            assert int(v[0]) == int(self.example_nil_record['year'])
            assert int(v[1]) == int(self.example_nil_record['month'])
            break

    @mock.patch.object(h, 'is_registry_domain', mock_is_registry_domain)
    def test_member_cannot_upload_records(self, app):
        template, _choice_fields = self._lc_pd_template()
        template_file = self._populate_good_template_file(template)

        offset = h.url_for('recombinant.preview_table',
                           resource_name=self.pd_type,
                           owner_org=self.org['name'])
        response = app.get(offset, extra_environ=self.extra_environ_member,
                           environ_overrides=self.environ_overrides_member,
                           follow_redirects=False)  # no need for redirects

        assert 'Create and update multiple records' not in response.body
        assert 'xls_update' not in response.body

        form_action = h.url_for('recombinant.upload',
                                resource_name=self.pd_type,
                                owner_org=self.org['name'])
        dataset_form = self._filled_upload_form(filestream=template_file)
        response = app.post(form_action,
                            data=dataset_form,
                            extra_environ=self.extra_environ_member,
                            environ_overrides=self.environ_overrides_member,
                            status=403,
                            follow_redirects=False)  # no need for redirects

        assert 'not authorized to update resource' in response.body

    @mock.patch.object(h, 'flash_success', flashes.mock_flash)
    @mock.patch.object(h, 'get_flashed_messages', flashes.mock_get_flashed_messages)
    @mock.patch.object(h, 'is_registry_domain', mock_is_registry_domain)
    def test_editor_can_upload_records(self, app):
        template, _choice_fields = self._lc_pd_template()
        template_file = self._populate_good_template_file(template)

        offset = h.url_for('recombinant.preview_table',
                           resource_name=self.pd_type,
                           owner_org=self.org['name'])
        response = app.get(offset, extra_environ=self.extra_environ_editor,
                           environ_overrides=self.environ_overrides_editor,
                           follow_redirects=False)  # no need for redirects

        assert 'Create and update multiple records' in response.body

        form_action = h.url_for('recombinant.upload',
                                resource_name=self.pd_type,
                                owner_org=self.org['name'])
        dataset_form = self._filled_upload_form(filestream=template_file)
        response = app.post(form_action,
                            data=dataset_form,
                            extra_environ=self.extra_environ_editor,
                            environ_overrides=self.environ_overrides_editor,
                            follow_redirects=True)  # expecting redirect

        assert 'Your file was successfully uploaded into the central system.' in response.body

    @mock.patch.object(h, 'flash_success', flashes.mock_flash)
    @mock.patch.object(h, 'get_flashed_messages', flashes.mock_get_flashed_messages)
    @mock.patch.object(h, 'is_registry_domain', mock_is_registry_domain)
    def test_admin_can_upload_records(self, app):
        template, _choice_fields = self._lc_pd_template()
        template_file = self._populate_good_template_file(template)

        offset = h.url_for('recombinant.preview_table',
                           resource_name=self.pd_type,
                           owner_org=self.org['name'])
        response = app.get(offset, extra_environ=self.extra_environ_system,
                           environ_overrides=self.environ_overrides_system,
                           follow_redirects=False)  # no need for redirects

        assert 'Create and update multiple records' in response.body

        form_action = h.url_for('recombinant.upload',
                                resource_name=self.pd_type,
                                owner_org=self.org['name'])
        dataset_form = self._filled_upload_form(filestream=template_file)
        response = app.post(form_action,
                            data=dataset_form,
                            extra_environ=self.extra_environ_system,
                            environ_overrides=self.environ_overrides_system,
                            follow_redirects=True)  # expecting redirect

        assert 'Your file was successfully uploaded into the central system.' in response.body

    @mock.patch.object(h, 'is_registry_domain', mock_is_registry_domain)
    def test_member_cannot_validate_upload(self, app):
        template, _choice_fields = self._lc_pd_template()
        good_template_file = self._populate_good_template_file(template)

        offset = h.url_for('recombinant.preview_table',
                           resource_name=self.pd_type,
                           owner_org=self.org['name'])
        response = app.get(offset, extra_environ=self.extra_environ_member,
                           environ_overrides=self.environ_overrides_member,
                           follow_redirects=False)  # no need for redirects
        assert 'xls_update' not in response.body

        form_action = h.url_for('recombinant.upload',
                                resource_name=self.pd_type,
                                owner_org=self.org['name'])
        dataset_form = self._filled_upload_form(filestream=good_template_file,
                                                action='validate')
        response = app.post(form_action,
                            data=dataset_form,
                            extra_environ=self.extra_environ_member,
                            environ_overrides=self.environ_overrides_member,
                            status=403,
                            follow_redirects=False)  # no need for redirects

        assert 'not authorized to update resource' in response.body

    @mock.patch.object(h, 'flash_error', flashes.mock_flash)
    @mock.patch.object(h, 'flash_success', flashes.mock_flash)
    @mock.patch.object(h, 'get_flashed_messages', flashes.mock_get_flashed_messages)
    @mock.patch.object(h, 'is_registry_domain', mock_is_registry_domain)
    def test_editor_can_validate_upload(self, app):
        template, _choice_fields = self._lc_pd_template()
        good_template_file = self._populate_good_template_file(template)
        bad_template_file = self._populate_bad_template_file(template)

        offset = h.url_for('recombinant.preview_table',
                           resource_name=self.pd_type,
                           owner_org=self.org['name'])
        response = app.get(offset, extra_environ=self.extra_environ_editor,
                           environ_overrides=self.environ_overrides_editor,
                           follow_redirects=False)  # no need for redirects

        assert 'Create and update multiple records' in response.body

        form_action = h.url_for('recombinant.upload',
                                resource_name=self.pd_type,
                                owner_org=self.org['name'])
        dataset_form = self._filled_upload_form(filestream=bad_template_file,
                                                action='validate')
        response = app.post(form_action,
                            data=dataset_form,
                            extra_environ=self.extra_environ_editor,
                            environ_overrides=self.environ_overrides_editor,
                            follow_redirects=True)  # expecting redirect

        assert 'Year: Please enter a valid year' in response.body
        assert 'Month (1-12): Please enter a month number from 1-12' in response.body
        assert 'Number of Pages: This value must not be negative' in response.body

        dataset_form = self._filled_upload_form(filestream=good_template_file,
                                                action='validate')
        response = app.post(form_action,
                            data=dataset_form,
                            extra_environ=self.extra_environ_editor,
                            environ_overrides=self.environ_overrides_editor,
                            follow_redirects=True)  # expecting redirect

        assert 'No errors found.' in response.body

    @mock.patch.object(h, 'flash_error', flashes.mock_flash)
    @mock.patch.object(h, 'flash_success', flashes.mock_flash)
    @mock.patch.object(h, 'get_flashed_messages', flashes.mock_get_flashed_messages)
    @mock.patch.object(h, 'is_registry_domain', mock_is_registry_domain)
    def test_admin_can_validate_upload(self, app):
        template, _choice_fields = self._lc_pd_template()
        good_template_file = self._populate_good_template_file(template)
        bad_template_file = self._populate_bad_template_file(template)

        offset = h.url_for('recombinant.preview_table',
                           resource_name=self.pd_type,
                           owner_org=self.org['name'])
        response = app.get(offset, extra_environ=self.extra_environ_system,
                           environ_overrides=self.environ_overrides_system,
                           follow_redirects=False)  # no need for redirects

        assert 'Create and update multiple records' in response.body

        form_action = h.url_for('recombinant.upload',
                                resource_name=self.pd_type,
                                owner_org=self.org['name'])
        dataset_form = self._filled_upload_form(filestream=bad_template_file,
                                                action='validate')
        response = app.post(form_action,
                            data=dataset_form,
                            extra_environ=self.extra_environ_system,
                            environ_overrides=self.environ_overrides_system,
                            follow_redirects=True)  # expecting redirect

        assert 'Year: Please enter a valid year' in response.body
        assert 'Month (1-12): Please enter a month number from 1-12' in response.body
        assert 'Number of Pages: This value must not be negative' in response.body

        dataset_form = self._filled_upload_form(filestream=good_template_file,
                                                action='validate')
        response = app.post(form_action,
                            data=dataset_form,
                            extra_environ=self.extra_environ_system,
                            environ_overrides=self.environ_overrides_system,
                            follow_redirects=True)  # expecting redirect

        assert 'No errors found.' in response.body

    def _populate_good_template_file(self, template):
        for i, v in enumerate(['2023',
                               '7',
                               'B-8019',
                               'This is an English Summary',
                               'This is a French Summary',
                               'DA',
                               '80',
                               'This is an English Comment',
                               'This is a French Comment']):
            fill_cell(sheet=template.active,
                      row=DATA_FIRST_ROW,
                      column=(i + DATA_FIRST_COL_NUM),
                      value=v,
                      style='reco_ref_value')
        good_template_file = BytesIO()
        template.save(good_template_file)
        good_template_file.seek(0, 0)
        return good_template_file

    def _populate_bad_template_file(self, template):
        for i, v in enumerate(['1978',
                               '20',
                               'B-8019',
                               'This is an English Summary',
                               'This is a French Summary',
                               'DA',
                               '-18',
                               'This is an English Comment',
                               'This is a French Comment']):
            fill_cell(sheet=template.active,
                      row=DATA_FIRST_ROW,
                      column=(i + DATA_FIRST_COL_NUM),
                      value=v,
                      style='reco_ref_value')
        bad_template_file = BytesIO()
        template.save(bad_template_file)
        bad_template_file.seek(0, 0)
        return bad_template_file

    def _filled_upload_form(self, filestream, action='upload'):
        return {
            'xls_update': (filestream, '{}_en_{}.xlsx'.format(self.pd_type, self.org['name'])),
            'resource_name': self.pd_type,
            action: ''
        }

    @mock.patch.object(h, 'is_registry_domain', mock_is_registry_domain)
    def test_member_cannot_delete_records(self, app):
        records_to_delete = self._prepare_records_to_delete()

        offset = h.url_for('recombinant.preview_table',
                           resource_name=self.pd_type,
                           owner_org=self.org['name'])
        response = app.get(offset, extra_environ=self.extra_environ_member,
                           environ_overrides=self.environ_overrides_member,
                           follow_redirects=False)  # no need for redirects

        assert 'Create and update multiple records' not in response.body
        assert 'delete-form' not in response.body

        # members are no longer allowed to submit the bulk delete form
        form_action = h.url_for('recombinant.delete_records',
                                resource_name=self.pd_type,
                                owner_org=self.org['name'])
        response = app.post(form_action,
                            data=records_to_delete['form'],
                            extra_environ=self.extra_environ_member,
                            environ_overrides=self.environ_overrides_member,
                            status=403,
                            follow_redirects=False)  # no need for redirects

        assert 'not authorized to update resource' in response.body

        records_to_delete['form']['confirm'] = ''
        response = app.post(form_action,
                            data=records_to_delete['form'],
                            extra_environ=self.extra_environ_member,
                            environ_overrides=self.environ_overrides_member,
                            status=403,
                            follow_redirects=False)  # no need for redirects

        assert 'not authorized to update resource' in response.body

    @mock.patch.object(h, 'flash_success', flashes.mock_flash)
    @mock.patch.object(h, 'get_flashed_messages', flashes.mock_get_flashed_messages)
    @mock.patch.object(h, 'is_registry_domain', mock_is_registry_domain)
    def test_editor_can_delete_records(self, app):
        records_to_delete = self._prepare_records_to_delete()

        offset = h.url_for('recombinant.preview_table',
                           resource_name=self.pd_type,
                           owner_org=self.org['name'])

        response = app.get(offset, extra_environ=self.extra_environ_editor,
                           environ_overrides=self.environ_overrides_editor,
                           follow_redirects=False)  # no need for redirects
        assert 'Create and update multiple records' in response.body

        form_action = h.url_for('recombinant.delete_records',
                                resource_name=self.pd_type,
                                owner_org=self.org['name'])
        response = app.post(form_action,
                            data=records_to_delete['form'],
                            extra_environ=self.extra_environ_editor,
                            environ_overrides=self.environ_overrides_editor,
                            follow_redirects=True)  # expecting redirect

        assert 'Confirm Delete' in response.body
        assert 'Are you sure you want to delete 2 records' in response.body

        records_to_delete['form']['confirm'] = ''
        response = app.post(form_action,
                            data=records_to_delete['form'],
                            extra_environ=self.extra_environ_editor,
                            environ_overrides=self.environ_overrides_editor,
                            follow_redirects=True)  # expecting redirect

        assert '2 deleted.' in response.body

    @mock.patch.object(h, 'flash_success', flashes.mock_flash)
    @mock.patch.object(h, 'get_flashed_messages', flashes.mock_get_flashed_messages)
    @mock.patch.object(h, 'is_registry_domain', mock_is_registry_domain)
    def test_admin_can_delete_records(self, app):
        records_to_delete = self._prepare_records_to_delete()

        offset = h.url_for('recombinant.preview_table',
                           resource_name=self.pd_type,
                           owner_org=self.org['name'])

        response = app.get(offset, extra_environ=self.extra_environ_system,
                           environ_overrides=self.environ_overrides_system,
                           follow_redirects=False)  # no need for redirects

        assert 'Create and update multiple records' in response.body

        form_action = h.url_for('recombinant.delete_records',
                                resource_name=self.pd_type,
                                owner_org=self.org['name'])
        response = app.post(form_action,
                            data=records_to_delete['form'],
                            extra_environ=self.extra_environ_system,
                            environ_overrides=self.environ_overrides_system,
                            follow_redirects=True)  # expecting redirect

        assert 'Confirm Delete' in response.body
        assert 'Are you sure you want to delete 2 records' in response.body

        records_to_delete['form']['confirm'] = ''
        response = app.post(form_action,
                            data=records_to_delete['form'],
                            extra_environ=self.extra_environ_system,
                            environ_overrides=self.environ_overrides_system,
                            follow_redirects=True)  # expecting redirect

        assert '2 deleted.' in response.body

    def _prepare_records_to_delete(self):
        _example_record = self.example_record.copy()
        original_request_number = _example_record['request_number']
        _example_record['request_number'] = 'B-8019'
        self._lc_create_pd_record(record=_example_record)
        records_to_delete = _example_record['request_number']
        # reset example record request number to original
        _example_record['request_number'] = original_request_number
        resource_id = self._lc_create_pd_record(return_field='id', record=_example_record)
        records_to_delete += '\n{}'.format(_example_record['request_number'])
        return {
            'resource_id': resource_id,
            'form': {
                'bulk-delete': records_to_delete
            }
        }
