#!/usr/bin/env python3
"""Entry point of the CDK app (cdk.json runs it). Context comes from scripts/ops.sh."""

import sys

import aws_cdk as cdk
from team_assistant_infra.stack import build_app

try:
    build_app(cdk.App()).synth()
except ValueError as error:
    sys.exit(f"error: {error}")
