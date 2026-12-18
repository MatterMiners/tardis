from cobald.composite.weighted import WeightedComposite
from cobald.daemon.core.config import add_constructor_plugins

from tardis.configuration.configuration import Configuration
from tardis.resources.poolfactory import create_composite_pool
from tardis.rest.app.cli import app as cli_app
from tardis.rest.service import RestService
from tardis.utilities.executors.shellexecutor import ShellExecutor
from tardis.utilities.executors.sshexecutor import DupingSSHExecutor, SSHExecutor
from tardis.utilities.simulators.periodicvalue import PeriodicValue
from tardis.utilities.simulators.randomgauss import RandomGauss

from importlib.metadata import distribution, entry_points
from pathlib import Path
from types import MappingProxyType
from unittest import TestCase

import ast
import os
import re
import subprocess
import sysconfig
import yaml

YAML_CONSTRUCTORS_GROUP = "cobald.config.yaml_constructors"
SECTIONS_GROUP = "cobald.config.sections"
CONSOLE_SCRIPTS_GROUP = "console_scripts"

EXPECTED_YAML_CONSTRUCTORS = MappingProxyType(
    {
        "TardisPoolFactory": create_composite_pool,
        "TardisPeriodicValue": PeriodicValue,
        "TardisRandomGauss": RandomGauss,
        "TardisRestApi": RestService,
        "TardisDupingSSHExecutor": DupingSSHExecutor,
        "TardisSSHExecutor": SSHExecutor,
        "TardisShellExecutor": ShellExecutor,
    }
)

# smallest TARDIS configuration for which !TardisPoolFactory builds a pool:
# one fake site with one machine type, no plugins
POOL_FACTORY_CONFIGURATION = """
BatchSystem:
  adapter: FakeBatchSystem
Sites:
  - name: Fake
    adapter: FakeSite
    quota: 8
Fake:
  api_response_delay: 0
  resource_boot_time: 0
  MachineTypes:
    - m1.infinity
"""

NOT_INSTALLED_HINT = (
    "entry points of cobald-tardis not found, "
    "install the package (pip install -e .) before running the tests"
)


DISTRIBUTION_NAME = "cobald-tardis"

SETUP_PY = Path(__file__).resolve().parents[2] / "setup.py"


def normalize(name):
    return re.sub(r"[-_.]+", "-", name).lower()


def get_entry_points(group):
    """
    Return the entry points of ``group`` provided by cobald-tardis

    Entry points of other distributions (cobald itself, third-party plugins)
    share the same groups and are ignored.
    """
    return [
        entry
        for entry in entry_points(group=group)
        if normalize(entry.dist.name) == DISTRIBUTION_NAME
    ]


def get_setup_entry_points():
    """
    Return the entry points declared in ``setup.py`` as (group, name, value)

    The ``entry_points`` argument of the ``setup()`` call is a literal, so it
    is read with :py:mod:`ast` without running ``setup.py``.
    """
    with open(SETUP_PY) as setup_file:
        tree = ast.parse(setup_file.read())
    for node in ast.walk(tree):
        # setup(...)
        if isinstance(node, ast.Call) and getattr(node.func, "id", None) == "setup":
            for keyword in node.keywords:
                # setup(..., entry_points = value, ...)
                if keyword.arg == "entry_points":
                    declared = ast.literal_eval(keyword.value)
                    break
            else:
                raise RuntimeError(
                    "Could not extract 'setup(entry_points=...)' argument "
                    f"from {SETUP_PY}"
                )
            break
    else:
        raise RuntimeError(f"Could not extract 'setup(...)' call from {SETUP_PY}")
    return {
        (group, *(part.strip() for part in entry.split("=", 1)))
        for group, entries in declared.items()
        for entry in entries
    }


class TestInstalledMetadata(TestCase):
    """
    Test that the installed metadata matches the entry points in ``setup.py``.

    The other tests read the entry points from the installed metadata. If it is
    outdated, for example a stale ``*.egg-info`` in the repository root that
    comes first on ``sys.path``, they would check old entry points.
    """

    def test_matches_setup_py(self):
        installed = {
            (entry.group, entry.name, entry.value)
            for entry in distribution(DISTRIBUTION_NAME).entry_points
        }
        self.assertEqual(
            installed,
            get_setup_entry_points(),
            "installed metadata of cobald-tardis does not match setup.py, "
            "reinstall the package (pip install -e .) and remove stale "
            "*.egg-info directories in the repository root",
        )


class TestYAMLConstructorEntryPoints(TestCase):
    """
    Tests for the YAML tags that TARDIS registers in ``setup.py``.

    COBalD discovers the tags through the entry point group
    ``cobald.config.yaml_constructors`` in the package metadata. These tests
    therefore need an installed package, as provided by ``pip install -e .``
    or by tox.
    """

    def setUp(self):
        self.entry_points = {
            entry.name: entry for entry in get_entry_points(YAML_CONSTRUCTORS_GROUP)
        }

    def test_registered(self):
        names = [entry.name for entry in get_entry_points(YAML_CONSTRUCTORS_GROUP)]
        self.assertTrue(names, NOT_INSTALLED_HINT)
        self.assertEqual(len(names), len(set(names)), f"duplicate tags: {names}")
        self.assertEqual(set(names), EXPECTED_YAML_CONSTRUCTORS.keys())

    def test_targets(self):
        for name, target in EXPECTED_YAML_CONSTRUCTORS.items():
            with self.subTest(name=name):
                self.assertIn(name, self.entry_points, NOT_INSTALLED_HINT)
                self.assertIs(self.entry_points[name].load(), target)

    def test_construction_by_yaml(self):
        # use a dedicated loader, since add_constructor_plugins modifies the
        # loader class it is given; derive it from SafeLoader rather than
        # COBalDLoader, so that it cannot inherit tags registered elsewhere
        class Loader(yaml.SafeLoader):
            pass

        add_constructor_plugins(YAML_CONSTRUCTORS_GROUP, Loader)

        self.assertTrue(
            {f"!{name}" for name in EXPECTED_YAML_CONSTRUCTORS}.issubset(
                Loader.yaml_constructors
            ),
            NOT_INSTALLED_HINT,
        )

        # !TardisPoolFactory without arguments reads the shared state of
        # Configuration; replace it for this test and restore it afterwards
        shared_state = Configuration._shared_state
        saved_state = dict(shared_state)
        self.addCleanup(
            lambda: (shared_state.clear(), shared_state.update(saved_state))
        )
        shared_state.clear()
        Configuration().update_config(yaml.safe_load(POOL_FACTORY_CONFIGURATION))

        content = yaml.load(
            """
            periodic_value: !TardisPeriodicValue
                period: 3600
                amplitude: 0.5
                offset: 0.5
                phase: 0
            random_gauss: !TardisRandomGauss
                mu: 0.0
                sigma: 1.0
                seed: 42
            rest_api: !TardisRestApi
                user_db_url: sqlite:///unused.db
            ssh_executor: !TardisSSHExecutor
                host: login.dorie.somewherein.de
                username: clown
            duping_ssh_executor: !TardisDupingSSHExecutor
                host: login.dorie.somewherein.de
                username: clown
                wrapper: /bin/sh
            shell_executor: !TardisShellExecutor
            pool_factory: !TardisPoolFactory
            """,
            Loader=Loader,
        )

        self.assertIsInstance(content["periodic_value"], PeriodicValue)
        self.assertIsInstance(content["random_gauss"], RandomGauss)
        self.assertIsInstance(content["rest_api"], RestService)
        self.assertEqual(content["rest_api"].user_db_url, "sqlite:///unused.db")
        # DupingSSHExecutor is a subclass of SSHExecutor, so compare exact types
        self.assertIs(type(content["ssh_executor"]), SSHExecutor)
        self.assertIs(type(content["duping_ssh_executor"]), DupingSSHExecutor)
        self.assertIsInstance(content["shell_executor"], ShellExecutor)
        pool = content["pool_factory"]
        self.assertIsInstance(pool, WeightedComposite)
        (site,) = pool.children
        self.assertEqual(site.maximum, 8)
        self.assertEqual([c.name for c in site.target.children], ["fake_m1.infinity"])


class TestConsoleScriptEntryPoints(TestCase):
    """
    Tests for the console scripts that TARDIS registers in ``setup.py``.

    The installer generates the scripts from the entry point group
    ``console_scripts`` in the package metadata. These tests therefore need an
    installed package, as provided by ``pip install -e .`` or by tox.
    """

    def test_registered(self):
        entries = get_entry_points(CONSOLE_SCRIPTS_GROUP)
        self.assertEqual(
            [entry.name for entry in entries], ["tardis-rest-admin"], NOT_INSTALLED_HINT
        )
        self.assertIs(entries[0].load(), cli_app)

    def test_tardis_rest_admin_help(self):
        # call the generated script itself, which is not necessarily on PATH
        script = os.path.join(sysconfig.get_path("scripts"), "tardis-rest-admin")
        self.assertTrue(os.path.isfile(script), NOT_INSTALLED_HINT)
        result = subprocess.run(
            [script, "--help"], capture_output=True, text=True, timeout=60
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("TARDIS REST API user management", result.stdout)


class TestSectionEntryPoints(TestCase):
    """
    Tests for the ``tardis`` configuration section that TARDIS registers in
    ``setup.py``.

    COBalD discovers the section through the entry point group
    ``cobald.config.sections`` in the package metadata. These tests therefore
    need an installed package, as provided by ``pip install -e .`` or by tox.
    """

    def test_tardis_section(self):
        entries = get_entry_points(SECTIONS_GROUP)
        self.assertEqual([entry.name for entry in entries], ["tardis"])
        self.assertIs(entries[0].load(), Configuration)
