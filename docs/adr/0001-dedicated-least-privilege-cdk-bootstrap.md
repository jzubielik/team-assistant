# 0001. Dedicated least-privilege CDK bootstrap

Status: accepted

## Context

CDK deploys through a bootstrap stack: an assets bucket, an image repository and 5 IAM
roles. The default bootstrap (`CDKToolkit`, qualifier `hnb659fds`) has 3 properties that
this project does not accept:

- Its CloudFormation execution role has `AdministratorAccess`. A deployment through that
  role can create any resource of the account, including IAM users and administrators.
- Its deploy, publishing and lookup roles trust every principal of the account.
- Its template creates a customer managed KMS key, which has a fixed monthly fee.

Threat model: an attacker controls what CloudFormation deploys through the bootstrap, by a
changed template or by a session that can assume the deploy role. A deployment under the
attacker's control must be able to create only this project's resources. The deployment
must not be able to create a role with more permissions than the agent needs at run time.

## Decision

- **Separate bootstrap.** Qualifier `teamasst`, toolkit stack `TeamAssistantToolkit`. The
  stack uses `DefaultStackSynthesizer(qualifier=...)`. A default bootstrap of the account is
  not changed.
- **Scoped execution policies instead of `AdministratorAccess`.** The stack
  `team-assistant-cdk-policies` (`infra/bootstrap/execution-policies.yaml`) holds the only
  policies of the execution role. `make bootstrap` deploys the stack with the operator's
  credentials. There are 6 policies, because a managed policy holds at most 6,144
  characters: `TeamAssistantCdkExecution`, `TeamAssistantCdkExecutionRoles`,
  `TeamAssistantCdkExecutionGateway`, `TeamAssistantCdkExecutionWeb`,
  `TeamAssistantCdkExecutionGuardrail`, `TeamAssistantCdkExecutionMemoryGateway`.
- **1 statement per resource type, scoped by name.** A resource type whose ARN holds a name
  is scoped to this project's name prefix. A resource type whose ARN holds a generated id is
  scoped by the tag `project=team-assistant`. CloudFront origin access controls and response
  headers policies have neither a name in the ARN nor tags, so the policy covers every
  origin access control and every response headers policy of the account.
- **Roles only under a path and with a boundary.** The execution role can create a role
  only under the path `/team-assistant/` and only with the permissions boundary
  `TeamAssistantCdkPermissionsBoundary-<env>`. The execution role can pass a role of that
  path only to `bedrock-agentcore.amazonaws.com` and `lambda.amazonaws.com`. The execution
  role cannot change the trust policy of a role, remove a boundary, create users, access
  keys or policies, or change the execution role's own policies or the toolkit roles.
- **Permissions boundary per environment.** The stack `team-assistant-<env>-boundary`
  (`infra/bootstrap/boundary.yaml`) is deployed before the environment's stack and deleted
  after the environment's stack. The boundary allows only the actions of the environment's
  roles, scoped to the environment's resource names. The boundary denies IAM, Organizations, account and Identity Center
  actions and `sts:AssumeRole*`.
- **Deploy roles trust only the deployer.** `scripts/bootstrap_template.py` copies the
  bootstrap template of the installed CDK command line and adds an `aws:PrincipalArn`
  condition to the trust policies of the deploy, file-publishing, image-publishing and
  lookup roles. The pattern is derived from the caller of `make bootstrap`. For IAM Identity
  Center the pattern matches every role of the caller's permission set. Cross-account trust
  statements are removed.
- **No customer managed KMS key.** `make bootstrap` passes
  `--bootstrap-kms-key-id AWS_MANAGED_KEY`.

## Consequences

- A resource type or action that the execution policies do not cover fails with
  `AccessDenied` in a stack event.
- The 2 IAM templates are deployed with the operator's credentials. A change to the
  templates is reviewed in the commit diff only.
- The execution role can create a role under `/team-assistant/` that trusts any principal.
  The boundary still limits that role, and the trust policy of that role cannot be changed
  later.
- Every principal of the operator's permission set can assume the deploy roles.
- `cdk synth` runs this repository's code with the operator's credentials.
- The project does not prevent the creation of a default bootstrap in the account.
