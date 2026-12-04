"""Make the CDK app's package importable: infra/ is a directory of scripts, not a package."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

# The CDK context of every test. The environment is never a name used for a deployment.
CONTEXT = {
    "env": "unittest",
    "account": "123456789012",
    "region": "eu-west-1",
    "login_suffix": "0a1b2c3d",
    "github_client_id": "placeholder",
}
