# Copyright European Organization for Nuclear Research (CERN) since 2012
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#    http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

import os
import pathlib
import subprocess  # noqa: S404 -- used only in tests to set up env
import tempfile
from datetime import datetime, timedelta

import pytest

from rucio.common.constants import HTTPMethod
from rucio.common.exception import CannotAuthenticate, ClientProtocolNotFound, ClientProtocolNotSupported, MissingClientParameter, RucioException
from rucio.common.utils import execute, generate_uuid
from rucio.tests.common import remove_config, skip_outside_gh_actions
from tests.mocks.mock_http_server import MockServer


@pytest.fixture()
def ssh_agent():
    socket_path = f"/tmp/pytest-agent-{generate_uuid()[:8]}.sock"
    pathlib.Path(socket_path).unlink(missing_ok=True)
    subprocess.Popen(["/usr/bin/ssh-agent", "-a", socket_path], stdout=subprocess.DEVNULL)
    os.environ['SSH_AUTH_SOCK'] = socket_path
    yield socket_path
    subprocess.Popen(["/usr/bin/ssh-agent", "-k", socket_path], stdout=subprocess.DEVNULL)
    os.environ.pop('SSH_AUTH_SOCK')


def _create_ssh_base_client(creds, vo):
    from rucio.client.baseclient import BaseClient

    class AuthHandler(MockServer.Handler):
        def do_GET(self):
            self.send_code_and_message(
                200,
                {'x-rucio-auth-token': 'sometoken', 'x-rucio-ssh-challenge-token': 'sometoken'},
                '')

    with MockServer(AuthHandler) as server:
        return BaseClient(account='root', auth_host=server.base_url, auth_type='ssh', creds=creds, vo=vo)


def _create_oidc_base_client(vo):
    from rucio.client.baseclient import BaseClient

    class OIDCMockHandler(MockServer.Handler):
        def do_GET(self):
            host, port = self.server.server_address
            poll_url = f'http://{host}:{port}/poll_for_token'
            if 'oidc_refresh' in self.path:
                self.send_code_and_message(200, {}, '')
            elif 'auth/oidc' in self.path:
                self.send_code_and_message(200, {'X-Rucio-OIDC-Auth-URL': poll_url}, '')
            else:
                self.send_code_and_message(200, {'X-Rucio-Auth-Token': 'fake-oidc-token-for-test'}, '')

    with MockServer(OIDCMockHandler) as server:
        return BaseClient(
            rucio_host=server.base_url,
            auth_host=server.base_url,
            account='root',
            auth_type='oidc',
            creds={'oidc_polling': True},
            vo=vo,
        )


@pytest.fixture
def client_token_path_override(file_config_mock, function_scope_prefix, tmp_path):
    """
    Ensure each running client has a different path for the token, otherwise tests cannot run in parallel
    """
    from rucio.common.config import config_set
    config_set('client', 'auth_token_file_path', str(tmp_path / f'{function_scope_prefix}token'))


@pytest.fixture
def setup_oidc_config(tmp_path, monkeypatch):
    from rucio.common.config import config_set

    def _setup(refresh_active=True):
        token_dir = tmp_path / 'rucio_tokens'
        token_file = token_dir / 'token'
        config_set('client', 'auth_token_file_path', str(token_file))
        config_set('client', 'auth_oidc_refresh_active', str(refresh_active))
        monkeypatch.setattr('rucio.client.baseclient.wlcg_token_discovery', lambda: None)
        return token_dir, token_file

    return _setup


@pytest.mark.usefixtures("client_token_path_override")
class TestBaseClient:
    """ To test Clients"""

    from rucio.common.config import config_get

    cacert = config_get('test', 'cacert')
    usercert = config_get('test', 'usercert')
    userkey = config_get('test', 'userkey')

    def test_userpass(self, vo):
        """ CLIENTS (BASECLIENT): authenticate with userpass."""
        creds = {'username': 'ddmlab', 'password': 'secret'}
        from rucio.client.baseclient import BaseClient
        client = BaseClient(account='root', ca_cert=self.cacert, auth_type='userpass', creds=creds, vo=vo)
        print(client)

    def test_userpass_wrong_creds(self, vo):
        """ CLIENTS (BASECLIENT): try to authenticate with wrong username."""
        creds = {'username': 'wrong', 'password': 'secret'}
        from rucio.client.baseclient import BaseClient

        with pytest.raises(CannotAuthenticate):
            BaseClient(account='root', ca_cert=self.cacert, auth_type='userpass', creds=creds, vo=vo)

    def test_userpass_no_ca_cert(self, vo):
        """ CLIENTS (BASECLIENT): authenticate with userpass without ca cert."""
        creds = {'username': 'wrong', 'password': 'secret'}
        from rucio.client.baseclient import BaseClient

        with pytest.raises(CannotAuthenticate):
            BaseClient(account='root', auth_type='userpass', creds=creds, vo=vo)

    def test_userpass_no_creds_passed(self, vo):
        """ CLIENTS (BASECLIENT): authenticate with userpass, with no credentials passed"""
        from rucio.client.baseclient import BaseClient

        client = BaseClient(account='root', ca_cert=self.cacert, auth_type='userpass', creds=None, vo=vo)
        assert client.creds['username'] == 'ddmlab'
        assert client.creds['password'] == 'secret'

    @skip_outside_gh_actions
    def test_x509(self, vo):
        """ CLIENTS (BASECLIENT): authenticate with x509."""
        from rucio.client.baseclient import BaseClient

        creds = {'client_cert': self.usercert,
                 'client_key': self.userkey}
        BaseClient(account='root', ca_cert=self.cacert, auth_type='x509', creds=creds, vo=vo)

    @pytest.mark.parametrize("cert_path", ["", '/opt/rucio/etc/web/notthere.crt'])
    def test_x509_non_existing_cert(self, vo, cert_path):
        """ CLIENTS (BASECLIENT): authenticate with x509 with missing certificate."""
        creds = {'client_cert': cert_path}
        from rucio.client.baseclient import BaseClient

        with pytest.raises(MissingClientParameter, match=rf"X\.509 client certificate not found: '{cert_path}'"):
            BaseClient(account='root', ca_cert=self.cacert, auth_type='x509', creds=creds, vo=vo)

    def test_client_rucio_protocol_not_supported(self, vo):
        """ CLIENTS (BASECLIENT): try to pass a rucio host with a not supported protocol."""
        creds = {'username': 'ddmlab', 'password': 'secret'}
        from rucio.client.baseclient import BaseClient

        with pytest.raises(ClientProtocolNotSupported):
            BaseClient(rucio_host='junk://localhost', auth_host='http://localhost', account='root', auth_type='userpass', creds=creds, vo=vo)

    def test_client_auth_protocol_not_supported(self, vo):
        """ CLIENTS (BASECLIENT): try to pass an auth host with a not supported protocol."""
        creds = {'username': 'ddmlab', 'password': 'secret'}
        from rucio.client.baseclient import BaseClient

        with pytest.raises(ClientProtocolNotSupported):
            BaseClient(rucio_host='https://localhost', auth_host='junk://localhost', account='root', auth_type='userpass', creds=creds, vo=vo)

    def test_client_rucio_and_auth_protocol_not_supported(self, vo):
        """ CLIENTS (BASECLIENT): try to pass both a rucio and auth host with a not supported protocol."""
        creds = {'username': 'ddmlab', 'password': 'secret'}
        from rucio.client.baseclient import BaseClient

        with pytest.raises(ClientProtocolNotSupported):
            BaseClient(rucio_host='junk://localhost', auth_host='junk://localhost', account='root', auth_type='userpass', creds=creds, vo=vo)

    def test_client_rucio_protocol_not_found(self, vo):
        """ CLIENTS (BASECLIENT): try to pass a rucio host with a missing protocol."""
        creds = {'username': 'ddmlab', 'password': 'secret'}
        from rucio.client.baseclient import BaseClient

        with pytest.raises(ClientProtocolNotFound):
            BaseClient(rucio_host='localhost', auth_host='https://localhost', account='root', auth_type='userpass', creds=creds, vo=vo)

    def test_client_auth_protocol_not_found(self, vo):
        """ CLIENTS (BASECLIENT): try to pass an auth host with a not supported protocol."""
        creds = {'username': 'ddmlab', 'password': 'secret'}
        from rucio.client.baseclient import BaseClient

        with pytest.raises(ClientProtocolNotFound):
            BaseClient(rucio_host='http://localhost', auth_host='localhost', account='root', auth_type='userpass', creds=creds, vo=vo)

    def test_client_rucio_and_auth_protocol_not_found(self, vo):
        """ CLIENTS (BASECLIENT): try to pass both a rucio and auth host with a missing protocol."""
        creds = {'username': 'ddmlab', 'password': 'secret'}
        from rucio.client.baseclient import BaseClient

        with pytest.raises(ClientProtocolNotFound):
            BaseClient(rucio_host='localhost', auth_host='localhost', account='root', auth_type='userpass', creds=creds, vo=vo)

    def test_retry_on_502_always_fail(self, vo):
        """ CLIENTS (BASECLIENT): Ensure client retries on 502 error codes, but fails on repeated errors"""
        from rucio.client.baseclient import BaseClient

        class AlwaysFailWith502(MockServer.Handler):
            def do_GET(self):
                self.send_code_and_message(502, {}, '')

        with MockServer(AlwaysFailWith502) as server:
            with pytest.raises(CannotAuthenticate):
                creds = {'username': 'ddmlab', 'password': 'secret'}
                BaseClient(rucio_host=server.base_url, auth_host=server.base_url, account='root', auth_type='userpass', creds=creds, vo=vo)

            with pytest.raises(RucioException):
                creds = {'client_cert': self.usercert,
                         'client_key': self.userkey}
                BaseClient(rucio_host=server.base_url, auth_host=server.base_url, account='root', ca_cert=self.cacert, auth_type='x509', creds=creds, vo=vo)

    def test_oidc_auth_creates_token_directory_when_no_directory_exists(self, vo, setup_oidc_config):
        """ CLIENTS (BASECLIENT): OIDC auth creates the token dir when absent """
        token_dir, token_file = setup_oidc_config()

        _create_oidc_base_client(vo)

        assert token_dir.is_dir()
        assert (token_dir.stat().st_mode & 0o777) == 0o700
        assert token_file.read_text() == 'fake-oidc-token-for-test'

    def test_oidc_auth_uses_existing_token_directory_when_directory_exists(self, vo, setup_oidc_config):
        """ CLIENTS (BASECLIENT): OIDC auth reuses an existing token dir without replacing it """
        token_dir, token_file = setup_oidc_config()

        token_dir.mkdir(mode=0o700)
        (token_dir / 'fake').write_text('keep me')

        _create_oidc_base_client(vo)

        assert (token_dir / 'fake').read_text() == 'keep me'
        assert token_file.read_text() == 'fake-oidc-token-for-test'

    def test_oidc_auth_without_refresh_active(self, vo, setup_oidc_config):
        """ CLIENTS (BASECLIENT): OIDC auth creates the token dir when absent and refresh inactive"""
        token_dir, token_file = setup_oidc_config(refresh_active=False)

        _create_oidc_base_client(vo)

        assert token_dir.is_dir()
        assert token_file.read_text() == 'fake-oidc-token-for-test'

    def test_retry_on_502_succeeds_eventually(self, vo):
        """ CLIENTS (BASECLIENT): Ensure client retries on 502 error codes"""
        invocations = []
        from rucio.client.baseclient import BaseClient

        class FailTwiceWith502(MockServer.Handler):
            def do_GET(self, invocations=invocations):
                invocations.append(self.path)
                if len(invocations) <= 2:
                    self.send_code_and_message(502, {}, '')
                else:
                    self.send_code_and_message(200, {'x-rucio-auth-token': 'sometoken'}, '')

        start_time = datetime.utcnow()
        with MockServer(FailTwiceWith502) as server:
            creds = {'username': 'ddmlab', 'password': 'secret'}
            del invocations[:]
            client = BaseClient(rucio_host=server.base_url, auth_host=server.base_url, account='root', auth_type='userpass', creds=creds, vo=vo)
            del invocations[:]
            client._send_request(server.base_url, method=HTTPMethod.GET)  # noqa
        # The client did back-off multiple times before succeeding: 2 * 0.25s (authentication) + 2 * 0.25s (request) = 1s
        assert datetime.utcnow() - start_time > timedelta(seconds=0.9)

    def test_ssh_auth_no_password(self, vo):
        """Test a non-password protected SSH key can be used to authenticate"""
        ssh_private_key = "$HOME/.ssh/ruciouser_sshkey"  # key from dev containers
        creds = {"ssh_private_key": ssh_private_key}
        client = _create_ssh_base_client(creds, vo)
        assert client.auth_token is not None

        creds = {"ssh_private_key": "/not/a/real/path"}
        with pytest.raises(CannotAuthenticate):
            _create_ssh_base_client(creds, vo)

        # Not passing the auth creds to begin with
        creds = {}
        with pytest.raises(MissingClientParameter):
            _create_ssh_base_client(creds, vo)

    def test_ssh_auth_agent(self, vo, ssh_agent):
        """Use the SSH Agent and a password protected SSH key"""
        # Create a signed + protected SSH key
        tmp_file = f"/root/.ssh/{generate_uuid()}"
        password = "123456789"
        execute(f"ssh-keygen -q -b 4096 -f '{tmp_file}' -N '{password}' -t rsa")

        # Start add in the new key + password to the SSH agent
        try:
            workdir = pathlib.Path(tempfile.mkdtemp())
            password_script = workdir / "ask_password"
            password_script.write_text(f"#!/bin/sh\necho {password}\n")
            password_script.chmod(0o700)
            agent_env = {
                **os.environ,
                "SSH_AUTH_SOCK": ssh_agent,
                "SSH_ASKPASS": str(password_script),
                "SSH_ASKPASS_REQUIRE": "force",
            }
            subprocess.run(["/usr/bin/ssh-add", tmp_file], env=agent_env, check=True)

            # Ask the server to use this new key
            creds = {"ssh_private_key": tmp_file}
            client = _create_ssh_base_client(creds, vo)
            assert client.auth_token is not None

        finally:
            os.remove(tmp_file)
            os.remove(tmp_file + ".pub")

    def test_ssh_auth_password_protected(self, vo):
        """When password protected, ssh auth fails when no agent is active."""
        tmp_file = f"/root/.ssh/{generate_uuid()}"
        password = "123456789"
        execute(f"ssh-keygen -q -b 4096 -f '{tmp_file}' -N '{password}' -t rsa")
        try:
            creds = {"ssh_private_key": tmp_file}
            with pytest.raises(CannotAuthenticate):
                _create_ssh_base_client(creds, vo)
        finally:
            os.remove(tmp_file)
            os.remove(tmp_file + ".pub")

    def test_ssh_auth_agent_without_password(self, vo, ssh_agent):
        """Fails to authenticate with SSH Agent exists but password is not registered"""
        tmp_file = f"/root/.ssh/{generate_uuid()}"
        password = "123456789"
        execute(f"ssh-keygen -q -b 4096 -f '{tmp_file}' -N '{password}' -t rsa")
        try:
            creds = {"ssh_private_key": tmp_file}
            with pytest.raises(CannotAuthenticate):
                _create_ssh_base_client(creds, vo)
        finally:
            os.remove(tmp_file)
            os.remove(tmp_file + ".pub")

    def test_ssh_agent_select_correct_key(self, vo, ssh_agent):
        """SSH Agent can correctly pick the signer when multiple keys are present"""
        tmp_files = [f"/root/.ssh/{generate_uuid()}" for _ in range(5)]
        passwords = [generate_uuid()[:8] for _ in range(5)]
        try:
            # Add multiple keys and passwords
            for f, pwd in zip(tmp_files, passwords):
                execute(f"ssh-keygen -q -b 4096 -f '{f}' -N '{pwd}' -t rsa")
                workdir = pathlib.Path(tempfile.mkdtemp())
                password_script = workdir / "ask_password"
                password_script.write_text(f"#!/bin/sh\necho {pwd}\n")
                password_script.chmod(0o700)
                agent_env = {
                    **os.environ,
                    "SSH_AUTH_SOCK": ssh_agent,
                    "SSH_ASKPASS": str(password_script),
                    "SSH_ASKPASS_REQUIRE": "force",
                }
                subprocess.run(["/usr/bin/ssh-add", f], env=agent_env, check=True)

            # Only want to auth against the first one, the password is already registered
            creds = {"ssh_private_key": tmp_files[0]}
            client = _create_ssh_base_client(creds, vo)
            assert client.auth_token is not None
        finally:
            for f in tmp_files:
                os.remove(f)
                os.remove(f + ".pub")

    def test_ssh_agent_missing_pubkey(self, vo, ssh_agent):
        """SSH Agent fails when pubkey missing"""

        tmp_file = f"/root/.ssh/{generate_uuid()}"
        password = "123456789"
        execute(f"ssh-keygen -q -b 4096 -f '{tmp_file}' -N '{password}' -t rsa")
        pub_key_path = f"/root/.ssh/moved/{generate_uuid()}.pub"
        os.makedirs(os.path.dirname(pub_key_path), exist_ok=True)
        os.rename(tmp_file + ".pub", pub_key_path)

        try:
            workdir = pathlib.Path(tempfile.mkdtemp())
            password_script = workdir / "ask_password"
            password_script.write_text(f"#!/bin/sh\necho {password}\n")
            password_script.chmod(0o700)
            agent_env = {
                **os.environ,
                "SSH_AUTH_SOCK": ssh_agent,
                "SSH_ASKPASS": str(password_script),
                "SSH_ASKPASS_REQUIRE": "force",
            }
            subprocess.run(["/usr/bin/ssh-add", tmp_file], env=agent_env, check=True)

            # Remove the public key from default location, nothing to match against
            creds = {"ssh_private_key": tmp_file}
            with pytest.raises(CannotAuthenticate):
                _create_ssh_base_client(creds, vo)

            # Manually specifying the pubkey works
            creds['ssh_public_key'] = pub_key_path
            client = _create_ssh_base_client(creds, vo)
            assert client.auth_token is not None
        finally:
            os.remove(tmp_file)
            os.remove(pub_key_path)


class TestRucioClients:
    """ To test Clients"""

    marker = '$> '

    def test_ping(self, vo):
        """ PING (CLIENT): Ping Rucio """

        creds = {'username': 'ddmlab', 'password': 'secret'}

        from rucio.client.client import Client
        from rucio.common.config import config_get

        cacert = config_get('test', 'cacert')
        client = Client(account='root', ca_cert=cacert, auth_type='userpass', creds=creds, vo=vo)
        print(client.ping())

    @pytest.mark.noparallel(reason='We temporarily remove the config file.')
    @remove_config
    def test_import_without_config_file(self, vo):
        """
        The Client should be importable without a config file, since it is
        configurable afterwards.

        We are in a fully configured environment with a default config file. We
        thus have to disable the access to it (move it) and make sure to run the
        code in a different environment.
        """

        exitcode, _, err = execute("python -c 'from rucio.client import Client'")
        print(exitcode, err)
        assert exitcode == 0
        assert "Could not load Rucio configuration file." not in err

    @pytest.mark.noparallel(reason='We temporarily remove the config file.')
    @remove_config
    def test_run_client_no_config(self, vo):
        rucio_host = "https://rucio:443"
        auth_host = "https://rucio:443"
        ca_cert = "/etc/grid-security/certificates/5fca1cb1.0"
        creds = {'username': 'ddmlab', 'password': 'secret'}

        from rucio.client.client import Client

        client = Client(
            rucio_host=rucio_host,
            auth_host=auth_host,
            ca_cert=ca_cert,
            account='root',
            auth_type='userpass',
            creds=creds,
            vo=vo)

        # Couple of basic calls
        # account
        assert client.whoami()['account'] == 'root'
        assert client.get_account('jdoe')['account'] == "jdoe"

        # config
        assert client.set_config_option("mock_section", "mock_option", value=0)

        # DID
        assert list(client.list_dids(scope='mock', filters={})) is not None

        # replica
        assert list(client.list_replicas(dids=[])) is not None

        # rse
        assert list(client.list_rses()) is not None

        # rule
        assert list(client.list_replication_rules()) is not None
