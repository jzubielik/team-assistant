"""The team-assistant stack and the function that builds the CDK app from context values."""

from __future__ import annotations

from pathlib import Path

import aws_cdk as cdk
from aws_cdk import aws_bedrock as bedrock
from aws_cdk import aws_bedrockagentcore as agentcore
from aws_cdk import aws_cloudfront as cloudfront
from aws_cdk import aws_cloudfront_origins as origins
from aws_cdk import aws_cognito as cognito
from aws_cdk import aws_ecr_assets as ecr_assets
from aws_cdk import aws_iam as iam
from aws_cdk import aws_lambda as lambda_
from aws_cdk import aws_s3 as s3
from aws_cdk import aws_secretsmanager as secretsmanager
from constructs import Construct

from team_assistant.config import (
    MEMORY_TARGET,
    NAMESPACES,
    TOKEN_CLAIMS,
    AgentConfig,
    claim_templates,
    load_config,
)
from team_assistant_infra.naming import (
    CDK_QUALIFIER,
    GATEWAY_TARGET,
    PROJECT,
    ROLE_PATH,
    Names,
    names,
)

REPO_ROOT = Path(__file__).resolve().parents[2]
# Where managed login sends the browser after login: the command-line client listens here.
CALLBACK_URL = "http://localhost:8976/callback"
# The web page on its development server (make web): after login and after logout.
# Cognito allows http only for localhost (developer guide, "App clients").
WEB_LOCAL_URL = "http://localhost:5173/"
# connect-src allows any https host; make deploy adds the exact gateway and login domain in a
# meta tag. Naming them here would make a cycle: distribution, gateway, Cognito client.
WEB_CSP = "; ".join(
    [
        "default-src 'self'",
        "script-src 'self'",
        "style-src 'self'",
        "img-src 'self'",
        "font-src 'self'",
        "connect-src 'self' https:",
        "object-src 'none'",
        "base-uri 'none'",
        "form-action 'self'",
        "frame-ancestors 'none'",
    ]
)

# The image always starts the agent under ADOT: tracing is switched by the environment.
TRACING_OFF = {
    # The Runtime adds none of its own OpenTelemetry settings to the container (devguide,
    # observability-configure).
    "DISABLE_ADOT_OBSERVABILITY": "true",
    # The OpenTelemetry SDK hands out spans that record nothing (sdk/trace/__init__.py).
    "OTEL_SDK_DISABLED": "true",
    "OTEL_TRACES_EXPORTER": "none",
    "OTEL_METRICS_EXPORTER": "none",
    "OTEL_LOGS_EXPORTER": "none",
    "OTEL_PYTHON_LOGGING_AUTO_INSTRUMENTATION_ENABLED": "false",
}

# Read by Strands and by ADOT (aws-opentelemetry-distro 0.22.0). OTEL_RESOURCE_ATTRIBUTES is
# left to the Runtime.
TRACING_ENVIRONMENT = {
    # Spans go to the agent's own log group, which `make destroy` deletes, not to the
    # account's shared aws/spans group.
    "UNIFIED_TRACES_DESTINATION_ENABLED": "true",
    # Strands: redact prompts, answers, the system prompt and tool input and output (an empty
    # list of unredacted attributes). Without the token, all of them are written into spans.
    "OTEL_SEMCONV_STABILITY_OPT_IN": "gen_ai_unredacted_attributes=",
    # ADOT would set this to true and record the content of Bedrock calls.
    "OTEL_INSTRUMENTATION_GENAI_CAPTURE_MESSAGE_CONTENT": "false",
    # ADOT would export Strands' metrics with tool-use and cycle ids as dimensions: a new
    # metric per call, and CloudWatch metrics cannot be deleted.
    "OTEL_METRICS_EXPORTER": "none",
    # ADOT would export every Python log line a second time; stdout is already captured.
    "OTEL_PYTHON_LOGGING_AUTO_INSTRUMENTATION_ENABLED": "false",
    # ADOT replaces these attributes of exception events before export.
    "AWS_REDACT_SPAN_ATTRIBUTES": "exception.message,exception.stacktrace",
    # ADOT's default list plus the clients of AWS and HTTP calls: their spans carry the error
    # text of a failed call (it can quote request values) and the address of the request.
    "OTEL_PYTHON_DISABLED_INSTRUMENTATIONS": ",".join(
        [
            *"http,sqlalchemy,psycopg2,pymysql,sqlite3,aiopg,asyncpg,mysql_connector".split(","),
            *"urllib3,requests,system_metrics,google-genai,jinja2".split(","),
            *"botocore,aiobotocore,urllib,httpx,httpx2,aiohttp-client".split(","),
        ]
    ),
}


class TeamAssistantStack(cdk.Stack):
    """One environment of team-assistant."""

    def __init__(
        self,
        scope: Construct,
        construct_id: str,
        *,
        names: Names,
        config: AgentConfig | None = None,
        github_client_id: str,
        **kwargs,
    ) -> None:
        super().__init__(scope, construct_id, **kwargs)
        self.names = names
        self.config = config or load_config()
        cdk.Tags.of(self).add("project", PROJECT)
        cdk.Tags.of(self).add("env", names.env)
        # The page's hosting first: Cognito and the Runtime need its address.
        self.web_url = self._web()
        self.user_pool, self.user_pool_client, self.exchange_client = self._users()
        self.memory = self._memory()
        self.guardrail = self._guardrail()
        self.github_provider = self._github(github_client_id)
        self.memory_gateway = self._memory_gateway()
        # The gateway first: the Runtime names it as the only caller it accepts.
        self.gateway = self._gateway()
        self.runtime = self._runtime()
        self.exchange_provider = self._exchange_provider()
        self.gateway_target = self._gateway_target()

    def _exchange_provider(self) -> agentcore.CfnOAuth2CredentialProvider:
        """The gateway's token exchange (RFC 8693) at this environment's user pool.

        The issued token has the exchange client's client_id, the only one the Runtime and the
        Memory gateway accept (docs/adr/0009).
        """
        secret = secretsmanager.Secret(
            self,
            "ExchangeSecret",
            secret_name=self.names.exchange_secret,
            description=(
                "Client secret of the app client that exchanges tokens for the gateway of "
                f"team-assistant {self.names.env}"
            ),
            # Cognito makes the secret; the template holds a reference to it, not its value.
            secret_object_value={
                "client_secret": cdk.SecretValue.resource_attribute(
                    self.exchange_client.node.default_child.attr_client_secret
                )
            },
            removal_policy=cdk.RemovalPolicy.DESTROY,
        )
        self.exchange_secret = secret
        Config = agentcore.CfnOAuth2CredentialProvider
        provider = Config(
            self,
            "ExchangeProvider",
            name=self.names.exchange_provider,
            credential_provider_vendor="CustomOauth2",
            oauth2_provider_config_input=Config.Oauth2ProviderConfigInputProperty(
                custom_oauth2_provider_config=Config.CustomOauth2ProviderConfigInputProperty(
                    oauth_discovery=Config.Oauth2DiscoveryProperty(
                        discovery_url=self.discovery_url
                    ),
                    client_id=self.exchange_client.user_pool_client_id,
                    client_authentication_method="CLIENT_SECRET_POST",
                    client_secret_source="EXTERNAL",
                    client_secret_config=Config.SecretReferenceProperty(
                        secret_id=secret.secret_arn, json_key="client_secret"
                    ),
                    on_behalf_of_token_exchange_config=Config.OnBehalfOfTokenExchangeConfigProperty(
                        grant_type="TOKEN_EXCHANGE",
                        # No actor token: the issued token is the user's, without an act claim.
                        token_exchange_grant_type_config=Config.TokenExchangeGrantTypeConfigProperty(
                            actor_token_content="NONE"
                        ),
                    ),
                )
            ),
        )
        return provider

    def _gateway_target(self) -> agentcore.CfnGatewayTarget:
        """The gateway's target: this environment's Runtime, called with the exchanged token."""
        stack = cdk.Stack.of(self)

        def arn(resource: str) -> str:
            return stack.format_arn(
                service="bedrock-agentcore",
                resource=resource,
                arn_format=cdk.ArnFormat.NO_RESOURCE_NAME,
            )

        # What the exchange takes: a workload access token for the gateway's own identity
        # (named after the gateway) and the token from the exchange provider.
        self.gateway_role.add_to_principal_policy(
            iam.PolicyStatement(
                sid="ExchangeUserTokens",
                actions=[
                    "bedrock-agentcore:GetWorkloadAccessToken",
                    "bedrock-agentcore:GetWorkloadAccessTokenForJWT",
                    "bedrock-agentcore:GetResourceOauth2Token",
                ],
                resources=[
                    arn("token-vault/default"),
                    self.exchange_provider.attr_credential_provider_arn,
                    arn("workload-identity-directory/default"),
                    arn(
                        "workload-identity-directory/default/workload-identity/"
                        f"{self.names.gateway}-*"
                    ),
                ],
            )
        )
        # AgentCore reads an EXTERNAL client secret with the caller's credentials.
        self.gateway_role.add_to_principal_policy(
            iam.PolicyStatement(
                sid="ExchangeSecret",
                actions=["secretsmanager:GetSecretValue"],
                resources=[self.exchange_secret.secret_arn],
            )
        )
        self._deny_user_id_access(self.gateway_role)
        runtime_arn = self.runtime.agent_runtime_arn
        # Invoking this one Runtime (and its endpoints) is all the gateway's role may do.
        self.gateway_role.add_to_principal_policy(
            iam.PolicyStatement(
                sid="InvokeThisRuntime",
                actions=["bedrock-agentcore:InvokeAgentRuntime"],
                resources=[runtime_arn, f"{runtime_arn}/runtime-endpoint/*"],
            )
        )
        Config = agentcore.CfnGatewayTarget
        target = Config(
            self,
            "GatewayTarget",
            name=GATEWAY_TARGET,
            description=f"The team-assistant Runtime, env {self.names.env}",
            gateway_identifier=self.gateway.attr_gateway_identifier,
            target_configuration=Config.TargetConfigurationProperty(
                http=Config.HttpTargetConfigurationProperty(
                    agentcore_runtime=Config.RuntimeTargetConfigurationProperty(arn=runtime_arn)
                )
            ),
            credential_provider_configurations=[
                Config.CredentialProviderConfigurationProperty(
                    credential_provider_type="OAUTH",
                    credential_provider=Config.CredentialProviderProperty(
                        oauth_credential_provider=Config.OAuthCredentialProviderProperty(
                            provider_arn=self.exchange_provider.attr_credential_provider_arn,
                            grant_type="TOKEN_EXCHANGE",
                            # The user's token carries this scope only; the issued token gets
                            # the scopes common to both.
                            scopes=["openid"],
                            custom_parameters={
                                # Cognito refuses the type AgentCore sends by default
                                # ("...:jwt").
                                "subject_token_type": (
                                    "urn:ietf:params:oauth:token-type:access_token"
                                ),
                                "audience": self.names.audience,
                            },
                        )
                    ),
                )
            ],
        )
        # The role's policy exists before the target is created.
        target.node.add_dependency(self.gateway_role)
        return target

    def _gateway(self) -> agentcore.CfnGateway:
        """The address clients call: checks the login token before anything reaches the agent.

        CfnGateway: the Gateway construct always sets the MCP protocol and has no target of the
        Runtime type (aws-cdk-lib 2.275.0).
        """
        stack = cdk.Stack.of(self)
        # Only this environment's gateway, in this account, can assume the role (a gateway id
        # is <name>-<10 characters>).
        role = iam.Role(
            self,
            "GatewayRole",
            path=ROLE_PATH,
            description=f"Service role of the team-assistant gateway, env {self.names.env}",
            assumed_by=iam.ServicePrincipal(
                "bedrock-agentcore.amazonaws.com",
                conditions={
                    "StringEquals": {"aws:SourceAccount": stack.account},
                    "ArnLike": {
                        "aws:SourceArn": stack.format_arn(
                            service="bedrock-agentcore",
                            resource=f"gateway/{self.names.gateway}-*",
                            arn_format=cdk.ArnFormat.NO_RESOURCE_NAME,
                        )
                    },
                },
            ),
        )
        Config = agentcore.CfnGateway
        gateway = Config(
            self,
            "Gateway",
            name=self.names.gateway,
            description=f"Entry to the team-assistant agent, env {self.names.env}",
            role_arn=role.role_arn,
            authorizer_type="CUSTOM_JWT",
            authorizer_configuration=Config.AuthorizerConfigurationProperty(
                custom_jwt_authorizer=Config.CustomJWTAuthorizerConfigurationProperty(
                    discovery_url=self.discovery_url,
                    allowed_clients=[self.user_pool_client.user_pool_client_id],
                    allowed_audience=[self.names.audience],
                )
            ),
        )
        self.gateway_role = role
        cdk.CfnOutput(self, "GatewayUrl", value=gateway.attr_gateway_url)
        return gateway

    def _memory_gateway(self) -> agentcore.CfnGateway:
        """The only way to Memory: permits a call only for the token's own actor id and namespaces
        (docs/adr/0008, docs/adr/0009).

        A gateway of its own: access rules refuse every call that no rule permits.
        """
        stack = cdk.Stack.of(self)
        # A gateway id is <name>-<10 characters>; the pattern avoids a reference to the
        # gateway from its own role.
        gateway_arns = stack.format_arn(
            service="bedrock-agentcore",
            resource=f"gateway/{self.names.memory_gateway}-*",
            arn_format=cdk.ArnFormat.NO_RESOURCE_NAME,
        )
        role = iam.Role(
            self,
            "MemoryGatewayRole",
            path=ROLE_PATH,
            description=f"Service role of the team-assistant Memory gateway, env {self.names.env}",
            assumed_by=iam.ServicePrincipal(
                "bedrock-agentcore.amazonaws.com",
                conditions={
                    "StringEquals": {"aws:SourceAccount": stack.account},
                    "ArnLike": {"aws:SourceArn": gateway_arns},
                },
            ),
        )
        engine = agentcore.CfnPolicyEngine(
            self,
            "MemoryAccessRules",
            name=self.names.policy_engine,
            description=f"Access rules of the team-assistant Memory gateway, env {self.names.env}",
        )
        # The role serves every user: which user's memory a call may reach is decided by the
        # access rules, before the gateway uses the role.
        role.add_to_principal_policy(
            iam.PolicyStatement(
                sid="MemoryOfTheTokensUser",
                # The actions the agent calls. No GetEvent: the session manager uses it only to
                # redact a message, which this agent never does.
                actions=[
                    "bedrock-agentcore:CreateEvent",
                    "bedrock-agentcore:ListEvents",
                    "bedrock-agentcore:ListSessions",
                    "bedrock-agentcore:DeleteEvent",
                    "bedrock-agentcore:ListMemoryRecords",
                    "bedrock-agentcore:RetrieveMemoryRecords",
                    "bedrock-agentcore:DeleteMemoryRecord",
                ],
                resources=[self.memory.attr_memory_arn],
            )
        )
        # What a gateway with access rules needs (AgentCore devguide, policy-permissions).
        role.add_to_principal_policy(
            iam.PolicyStatement(
                sid="ReadAccessRules",
                actions=["bedrock-agentcore:GetPolicyEngine"],
                resources=[engine.attr_policy_engine_arn],
            )
        )
        role.add_to_principal_policy(
            iam.PolicyStatement(
                sid="AskAccessRules",
                actions=[
                    "bedrock-agentcore:AuthorizeAction",
                    "bedrock-agentcore:PartiallyAuthorizeActions",
                ],
                resources=[engine.attr_policy_engine_arn, gateway_arns],
            )
        )
        guard = self._memory_guard()
        role.add_to_principal_policy(
            iam.PolicyStatement(
                sid="CallInterceptor",
                actions=["lambda:InvokeFunction"],
                resources=[guard.function_arn],
            )
        )
        Config = agentcore.CfnGateway
        gateway = Config(
            self,
            "MemoryGateway",
            name=self.names.memory_gateway,
            description=f"Entry to the team-assistant Memory, env {self.names.env}",
            role_arn=role.role_arn,
            authorizer_type="CUSTOM_JWT",
            authorizer_configuration=Config.AuthorizerConfigurationProperty(
                custom_jwt_authorizer=Config.CustomJWTAuthorizerConfigurationProperty(
                    discovery_url=self.discovery_url,
                    # Only a token the gateway exchanged for the agent's request: a token from a
                    # login is refused, so nobody reaches Memory except through the agent.
                    allowed_clients=[self.exchange_client.user_pool_client_id],
                    allowed_audience=[self.names.audience],
                )
            ),
            policy_engine_configuration=Config.GatewayPolicyEngineConfigurationProperty(
                arn=engine.attr_policy_engine_arn, mode="ENFORCE"
            ),
            # Runs before the access rules; checks the owner of summary records (_memory_guard).
            interceptor_configurations=[
                Config.GatewayInterceptorConfigurationProperty(
                    interception_points=["REQUEST"],
                    interceptor=Config.InterceptorConfigurationProperty(
                        lambda_=Config.LambdaInterceptorConfigurationProperty(
                            arn=guard.function_arn
                        )
                    ),
                    # The token is in the Authorization header.
                    input_configuration=Config.InterceptorInputConfigurationProperty(
                        pass_request_headers=True
                    ),
                )
            ],
        )
        # The role can read the access rules before the gateway is created.
        gateway.node.add_dependency(role)
        Target = agentcore.CfnGatewayTarget
        target = Target(
            self,
            "MemoryGatewayTarget",
            name=MEMORY_TARGET,
            description=f"The team-assistant Memory, env {self.names.env}",
            gateway_identifier=gateway.attr_gateway_identifier,
            target_configuration=Target.TargetConfigurationProperty(
                http=Target.HttpTargetConfigurationProperty(
                    connector=Target.HttpConnectorTargetConfigurationProperty(
                        source=Target.HttpConnectorSourceProperty(connector_id="agentcore-memory"),
                        parameters={"memoryId": self.memory.attr_memory_id},
                    )
                )
            ),
            credential_provider_configurations=[
                Target.CredentialProviderConfigurationProperty(
                    credential_provider_type="GATEWAY_IAM_ROLE"
                )
            ],
        )
        # The role's policy exists before the target is created.
        target.node.add_dependency(role)
        for name, statement in self._memory_rules(gateway.attr_gateway_arn).items():
            rule = agentcore.CfnPolicy(
                self,
                f"MemoryRule{name.title().replace('_', '')}",
                policy_engine_id=engine.attr_policy_engine_id,
                # With the environment: the API asks for a name unique in the account.
                name=f"{name}_{self.names.env.replace('-', '_')}",
                definition=agentcore.CfnPolicy.PolicyDefinitionProperty(
                    cedar=agentcore.CfnPolicy.CedarPolicyProperty(statement=statement)
                ),
            )
            # A rule is checked against the operations of the gateway's target.
            rule.node.add_dependency(target)
        cdk.CfnOutput(self, "MemoryGatewayUrl", value=gateway.attr_gateway_url)
        # For make deploy's step after the stack (scripts/ops.sh refresh_memory_rules).
        cdk.CfnOutput(self, "MemoryGatewayArn", value=gateway.attr_gateway_arn)
        cdk.CfnOutput(self, "MemoryRulesId", value=engine.attr_policy_engine_id)
        return gateway

    @staticmethod
    def _memory_rules(gateway_arn: str) -> dict[str, str]:
        """The access rules (Cedar), by name.

        A call for records must name the namespace the token carries in a claim (_token_claims):
        Cedar cannot build "/facts/<sub>/" from sub.
        """

        def rule(action: str, condition: str) -> str:
            return (
                f"permit(principal is AgentCore::OAuthUser, action {action}, "
                f'resource == AgentCore::Gateway::"{gateway_arn}") when {{ {condition} }};'
            )

        def operation(method: str, path: str) -> str:
            return f'AgentCore::Action::"{MEMORY_TARGET}___{method}:/memories/{{memoryId}}{path}"'

        def own(field: str, *claims: str, without: str | None = None) -> str:
            tags = " && ".join(f'principal.hasTag("{claim}")' for claim in claims)
            same = " || ".join(
                f'context.input.{field} == principal.getTag("{claim}")' for claim in claims
            )
            if len(claims) > 1:
                same = f"({same})"
            # A call for records may name a namespace in two fields; only the checked one may
            # be there.
            only = f" && !(context.input has {without})" if without else ""
            return f"{tags} && context has input && context.input has {field}{only} && {same}"

        session = "/actor/{actorId}/sessions/{sessionId}"
        list_events = operation("POST", session)
        list_records = operation("POST", "/memoryRecords")
        events = [
            list_events,
            operation("POST", "/actor/{actorId}/sessions"),  # ListSessions
            operation("POST", "/events"),  # CreateEvent
            operation("DELETE", f"{session}/events/{{eventId}}"),  # DeleteEvent
        ]
        claims = TOKEN_CLAIMS
        return {
            "own_events": rule(f"in [{', '.join(events)}]", own("actorId", "sub")),
            # bedrock-agentcore 1.26.0: for a new session the session manager also lists the events
            # of actor session_<session id> and fails when refused. No rule permits a write there.
            "earlier_layout": rule(
                f"== {list_events}",
                "context has input && context.input has actorId && "
                'context.input.actorId like "session_*"',
            ),
            # ListMemoryRecords: the agent lists the preferences by their exact namespace.
            "own_preferences": rule(
                f"== {list_records}",
                own("namespace", claims["preferences"], without="namespacePath"),
            ),
            # ListMemoryRecords and DeleteMemoryRecord of summaries, when a conversation is
            # deleted. Cedar has no prefix test and sees only the id of a deleted record: the
            # interceptor (_memory_guard) refuses another user's namespace and record.
            "summary_list": rule(
                f"== {list_records}",
                f'principal.hasTag("{claims["summaries"]}") && '
                "context has input && context.input has namespace && "
                "!(context.input has namespacePath) && "
                'context.input.namespace like "/summaries/*"',
            ),
            "summary_delete": rule(
                f"== {operation('DELETE', '/memoryRecords/{memoryRecordId}')}",
                # A condition every request meets is refused by the analyzer ("Overly
                # Permissive"): the token must carry the claim the interceptor checks.
                f'principal.hasTag("{claims["summaries"]}") && '
                "context has input && context.input has memoryRecordId && "
                'context.input.memoryRecordId like "mem-*"',
            ),
            # RetrieveMemoryRecords: the memory tools search facts and summaries.
            "own_records": rule(
                f"== {operation('POST', '/retrieve')}",
                own("namespacePath", claims["facts"], claims["summaries"], without="namespace"),
            ),
        }

    def _web(self) -> str:
        """The page's hosting: a private bucket behind CloudFront. Returns the page's address.

        make deploy uploads the files with aws s3 sync: BucketDeployment would add a Lambda
        function, a role and a CLI layer.
        """
        bucket = s3.Bucket(
            self,
            "PageBucket",
            bucket_name=self.names.web_bucket,
            block_public_access=s3.BlockPublicAccess.BLOCK_ALL,
            encryption=s3.BucketEncryption.S3_MANAGED,
            enforce_ssl=True,
            object_ownership=s3.ObjectOwnership.BUCKET_OWNER_ENFORCED,
            # make destroy empties the bucket first; no autoDeleteObjects (a Lambda function).
            removal_policy=cdk.RemovalPolicy.DESTROY,
        )
        headers = cloudfront.ResponseHeadersPolicy(
            self,
            "PageHeaders",
            response_headers_policy_name=f"{PROJECT}-{self.names.env}-web",
            comment=f"Security headers of the team-assistant page, env {self.names.env}",
            security_headers_behavior=cloudfront.ResponseSecurityHeadersBehavior(
                content_security_policy=cloudfront.ResponseHeadersContentSecurityPolicy(
                    content_security_policy=WEB_CSP, override=True
                ),
                strict_transport_security=cloudfront.ResponseHeadersStrictTransportSecurity(
                    access_control_max_age=cdk.Duration.days(365),
                    include_subdomains=True,
                    override=True,
                ),
                content_type_options=cloudfront.ResponseHeadersContentTypeOptions(override=True),
                frame_options=cloudfront.ResponseHeadersFrameOptions(
                    frame_option=cloudfront.HeadersFrameOption.DENY, override=True
                ),
                # The consent return carries a session id in its address: never sent on.
                referrer_policy=cloudfront.ResponseHeadersReferrerPolicy(
                    referrer_policy=cloudfront.HeadersReferrerPolicy.NO_REFERRER, override=True
                ),
            ),
        )
        distribution = cloudfront.Distribution(
            self,
            "PageDistribution",
            comment=f"team-assistant page, env {self.names.env}",
            default_root_object="index.html",
            # North America and Europe only: the cheapest class; the page is a demo.
            price_class=cloudfront.PriceClass.PRICE_CLASS_100,
            default_behavior=cloudfront.BehaviorOptions(
                origin=origins.S3BucketOrigin.with_origin_access_control(bucket),
                viewer_protocol_policy=cloudfront.ViewerProtocolPolicy.REDIRECT_TO_HTTPS,
                cache_policy=cloudfront.CachePolicy.CACHING_OPTIMIZED,
                response_headers_policy=headers,
            ),
        )
        url = f"https://{distribution.distribution_domain_name}"
        cdk.CfnOutput(self, "WebUrl", value=url)
        cdk.CfnOutput(self, "WebBucket", value=bucket.bucket_name)
        cdk.CfnOutput(self, "WebDistributionId", value=distribution.distribution_id)
        return url

    def _guardrail(self) -> bedrock.CfnGuardrail:
        """Checks the user's message and GitHub tool results (guard.py): PROMPT_ATTACK at LOW."""
        guardrail = bedrock.CfnGuardrail(
            self,
            "Guardrail",
            name=self.names.guardrail,
            blocked_input_messaging="Blocked: the text may hold instructions to the assistant.",
            # Required by the resource; the agent checks no model output.
            blocked_outputs_messaging="Blocked.",
            content_policy_config=bedrock.CfnGuardrail.ContentPolicyConfigProperty(
                filters_config=[
                    bedrock.CfnGuardrail.ContentFilterConfigProperty(
                        type="PROMPT_ATTACK", input_strength="LOW", output_strength="NONE"
                    )
                ]
            ),
        )
        cdk.CfnOutput(self, "GuardrailId", value=guardrail.attr_guardrail_id)
        return guardrail

    def _runtime(self) -> agentcore.Runtime:
        """The agent: a container on AgentCore Runtime (docs/adr/0003)."""
        runtime = agentcore.Runtime(
            self,
            "Runtime",
            runtime_name=self.names.runtime,
            description=f"team-assistant agent, env {self.names.env}",
            agent_runtime_artifact=agentcore.AgentRuntimeArtifact.from_asset(
                str(REPO_ROOT),
                file="docker/agent.Dockerfile",
                platform=ecr_assets.Platform.LINUX_ARM64,
            ),
            # Besides signature, issuer and expiry: client_id must be the exchange client (not a
            # token from a login) and aud this environment's audience.
            authorizer_configuration=agentcore.RuntimeAuthorizerConfiguration.using_cognito(
                self.user_pool, [self.exchange_client], [self.names.audience]
            ),
            # Headers are not passed to the agent unless listed; the agent reads the user id
            # from this one.
            request_header_configuration=agentcore.RequestHeaderConfiguration(
                allowlisted_headers=["Authorization"]
            ),
            environment_variables={
                "MEMORY_ID": self.memory.attr_memory_id,
                "MEMORY_GATEWAY_URL": self.memory_gateway.attr_gateway_url,
                "GITHUB_PROVIDER": self.names.github_provider,
                # The hosted page: its return page after a GitHub consent (config.return_url).
                "WEB_URL": self.web_url,
                "GUARDRAIL_ID": self.guardrail.attr_guardrail_id,
                **(TRACING_ENVIRONMENT if self.config.tracing else TRACING_OFF),
            },
            # V2 pins a session to the user who created it (the token's iss and sub) and refuses
            # another user's request for it. Named: independent of the service's default.
            platform_version=agentcore.PlatformVersion.V2,
            # A session that gets no request for 5 minutes is stopped (default: 15), so an
            # abandoned conversation stops holding memory sooner.
            lifecycle_configuration=agentcore.LifecycleConfiguration(
                idle_runtime_session_timeout=cdk.Duration.minutes(5)
            ),
        )
        # Only requests relayed by this environment's gateway are accepted, and only when the
        # gateway itself gets the token (token exchange): with JWT_PASSTHROUGH the Runtime refuses
        # it too. The construct's authorizer has no parameter for this (aws-cdk-lib 2.275.0).
        runtime.node.default_child.add_property_override(
            "AuthorizerConfiguration.CustomJWTAuthorizer.AllowedWorkloadConfiguration",
            {"HostingEnvironments": [{"Arn": self.gateway.attr_gateway_arn}]},
        )
        # The deploy permissions allow roles only under this path (docs/adr/0001).
        runtime.role.node.default_child.path = ROLE_PATH
        # The construct trusts runtime/<name>*, which also matches a Runtime whose name only
        # starts with this one. A Runtime id is <name>-<10 characters>.
        runtime.role.node.default_child.add_property_override(
            "AssumeRolePolicyDocument.Statement.0.Condition.ArnLike.aws:SourceArn",
            cdk.Stack.of(self).format_arn(
                service="bedrock-agentcore",
                resource=f"runtime/{self.names.runtime}-*",
                arn_format=cdk.ArnFormat.NO_RESOURCE_NAME,
            ),
        )
        self._grant_agent(runtime.role)
        cdk.CfnOutput(self, "RuntimeArn", value=runtime.agent_runtime_arn)
        return runtime

    def _grant_agent(self, role: iam.IRole) -> None:
        """What the agent's own code calls (docs/security.md lists every action of the role)."""
        partition, region, account = self.partition, self.region, self.account
        # A "global." inference profile routes to the model in any region, so the model is
        # allowed without a region and in this region (aws bedrock get-inference-profile).
        model = self.config.model_id.removeprefix("global.")
        role.add_to_principal_policy(
            iam.PolicyStatement(
                sid="InvokeConfiguredModel",
                actions=["bedrock:InvokeModel", "bedrock:InvokeModelWithResponseStream"],
                resources=[
                    f"arn:{partition}:bedrock:{region}:{account}:inference-profile/{self.config.model_id}",
                    f"arn:{partition}:bedrock:::foundation-model/{model}",
                    f"arn:{partition}:bedrock:{region}::foundation-model/{model}",
                ],
            )
        )
        # No Memory action: the agent reaches Memory through the Memory gateway, with the
        # user's token (_memory_gateway).
        # AgentCore uses this to let X-Ray deliver the agent's spans to the agent's own log
        # group (devguide, observability-configure and runtime-permissions).
        role.add_to_principal_policy(
            iam.PolicyStatement(
                sid="SpanDelivery",
                actions=["logs:PutResourcePolicy"],
                resources=[
                    cdk.Stack.of(self).format_arn(
                        service="logs",
                        resource="log-group",
                        resource_name=f"/aws/bedrock-agentcore/runtimes/{self.names.runtime}-*",
                        arn_format=cdk.ArnFormat.COLON_RESOURCE_NAME,
                    )
                ],
            )
        )
        role.add_to_principal_policy(
            iam.PolicyStatement(
                sid="CheckIncomingText",
                actions=["bedrock:ApplyGuardrail"],
                resources=[self.guardrail.attr_guardrail_arn],
            )
        )
        self._github_permissions(role)
        self._deny_user_id_access(role)
        # The Runtime construct allows the token actions on every workload identity of the account:
        # all but the agent's own are denied. AgentCore checks 2 resources, directory and identity.
        stack = cdk.Stack.of(self)
        directory = "workload-identity-directory/default"
        role.add_to_principal_policy(
            iam.PolicyStatement(
                sid="DenyOtherWorkloadIdentities",
                effect=iam.Effect.DENY,
                actions=[
                    "bedrock-agentcore:GetWorkloadAccessToken",
                    "bedrock-agentcore:GetWorkloadAccessTokenForJWT",
                ],
                not_resources=[
                    stack.format_arn(
                        service="bedrock-agentcore",
                        resource=resource,
                        arn_format=cdk.ArnFormat.NO_RESOURCE_NAME,
                    )
                    for resource in (
                        directory,
                        f"{directory}/workload-identity/{self.names.runtime}-*",
                    )
                ],
            )
        )

    def _deny_user_id_access(self, role: iam.IRole) -> None:
        """Deny the 2 actions that name a user by a plain id instead of a verified token.

        With them a caller could act for any user id (AgentCore developer guide,
        runtime-security-best-practices); the Runtime construct allows one of them by default.
        """
        role.add_to_principal_policy(
            iam.PolicyStatement(
                sid="DenyUserIdAccess",
                effect=iam.Effect.DENY,
                actions=[
                    "bedrock-agentcore:GetWorkloadAccessTokenForUserId",
                    "bedrock-agentcore:InvokeAgentRuntimeForUser",
                ],
                resources=["*"],
            )
        )

    def _github_permissions(self, role: iam.IRole) -> None:
        """What the agent needs to get a user's GitHub token and to complete a user's consent.

        No condition on the user: one role serves every user, named by the request's token.
        GetSecretValue: AgentCore reads an EXTERNAL client secret with the caller's credentials.
        """
        stack = cdk.Stack.of(self)

        def arn(resource: str) -> str:
            return stack.format_arn(
                service="bedrock-agentcore",
                resource=resource,
                arn_format=cdk.ArnFormat.NO_RESOURCE_NAME,
            )

        role.add_to_principal_policy(
            iam.PolicyStatement(
                sid="GithubTokens",
                actions=[
                    "bedrock-agentcore:GetResourceOauth2Token",
                    "bedrock-agentcore:CompleteResourceTokenAuth",
                ],
                resources=[
                    arn("token-vault/default"),
                    self.github_provider.attr_credential_provider_arn,
                    arn("workload-identity-directory/default"),
                    arn(
                        "workload-identity-directory/default/workload-identity/"
                        f"{self.names.runtime}-*"
                    ),
                ],
            )
        )
        role.add_to_principal_policy(
            iam.PolicyStatement(
                sid="GithubClientSecret",
                actions=["secretsmanager:GetSecretValue"],
                resources=[self.github_secret.secret_arn],
            )
        )

    def _memory(self) -> agentcore.CfnMemory:
        """Conversations and the long-term records extracted from them.

        CfnMemory: the Memory construct always creates an IAM role, which only strategies with
        overrides need.
        """
        # namespace_templates: the API marks `namespaces` as deprecated.
        Strategy = agentcore.CfnMemory.MemoryStrategyProperty
        strategies = [
            Strategy(
                user_preference_memory_strategy=agentcore.CfnMemory.UserPreferenceMemoryStrategyProperty(
                    name="preferences", namespace_templates=[NAMESPACES["preferences"]]
                )
            ),
            Strategy(
                semantic_memory_strategy=agentcore.CfnMemory.SemanticMemoryStrategyProperty(
                    name="facts", namespace_templates=[NAMESPACES["facts"]]
                )
            ),
            Strategy(
                summary_memory_strategy=agentcore.CfnMemory.SummaryMemoryStrategyProperty(
                    name="summaries", namespace_templates=[NAMESPACES["summaries"]]
                )
            ),
        ]
        memory = agentcore.CfnMemory(
            self,
            "Memory",
            name=self.names.memory,
            description=f"Conversations and long-term records of team-assistant {self.names.env}",
            event_expiry_duration=self.config.event_expiry_days,
            memory_strategies=strategies,
        )
        cdk.CfnOutput(self, "MemoryId", value=memory.attr_memory_id)
        return memory

    def _github(self, client_id: str) -> agentcore.CfnOAuth2CredentialProvider:
        """The AgentCore Identity credential provider of the environment's GitHub OAuth App.

        The client secret is referenced (EXTERNAL), never in the template: the stack creates a
        placeholder and make github writes the value.
        """
        secret = secretsmanager.Secret(
            self,
            "GithubClientSecret",
            secret_name=self.names.github_secret,
            description=f"Client secret of the GitHub OAuth App of team-assistant {self.names.env}",
            generate_secret_string=secretsmanager.SecretStringGenerator(
                secret_string_template="{}", generate_string_key="client_secret"
            ),
            removal_policy=cdk.RemovalPolicy.DESTROY,
        )
        Config = agentcore.CfnOAuth2CredentialProvider
        provider = Config(
            self,
            "GithubProvider",
            name=self.names.github_provider,
            credential_provider_vendor="GithubOauth2",
            oauth2_provider_config_input=Config.Oauth2ProviderConfigInputProperty(
                github_oauth2_provider_config=Config.GithubOauth2ProviderConfigInputProperty(
                    client_id=client_id,
                    client_secret_source="EXTERNAL",
                    client_secret_config=Config.SecretReferenceProperty(
                        secret_id=secret.secret_arn, json_key="client_secret"
                    ),
                )
            ),
        )
        self.github_secret = secret
        # The GitHub OAuth App must list this URL as a redirect URI (docs/runbook.md).
        cdk.CfnOutput(self, "GithubCallbackUrl", value=provider.attr_callback_url)
        return provider

    def _memory_guard(self) -> lambda_.Function:
        """The Memory gateway's request interceptor (docs/adr/0010): a list of records under
        /summaries/ must name the token's own summaries namespace, and a deleted record must lie
        in it. Every other request goes on to the access rules unchanged.

        The gateway validated the token before the interceptor runs. Any error refuses.
        """
        source = (
            "import base64, json\n"
            "import boto3\n"
            "from urllib.parse import unquote\n"
            "\n"
            f"CLAIM = {TOKEN_CLAIMS['summaries']!r}\n"
            'MEMORY = boto3.client("bedrock-agentcore")\n'
            "\n\n"
            "def _out(kind, value):\n"
            '    return {"interceptorOutputVersion": "1.0", "http": {kind: value}}\n'
            "\n\n"
            "def _refuse():\n"
            '    body = b\'{"message": "Request Denied: not the caller\\\'s summaries"}\'\n'
            '    return _out("transformedGatewayResponse", {"statusCode": 403,\n'
            '        "contentType": "application/json", "body": base64.b64encode(body).decode()})\n'
            "\n\n"
            "def _own(headers):\n"
            '    auth = next(v for k, v in headers.items() if k.lower() == "authorization")\n'
            '    part = auth.split(" ", 1)[1].split(".")[1]\n'
            '    claims = json.loads(base64.urlsafe_b64decode(part + "=" * (-len(part) % 4)))\n'
            "    own = claims[CLAIM]\n"
            '    if not own.startswith("/summaries/") or not own.endswith("/"):\n'
            '        raise ValueError("claim")\n'
            "    return own\n"
            "\n\n"
            "def handler(event, context):\n"
            '    request = event["http"]["gatewayRequest"]\n'
            '    passing = _out("transformedGatewayRequest", {"body": request.get("body")})\n'
            "    try:\n"
            '        parts = request["path"].split("/")[2:]\n'
            '        method = request["httpMethod"]\n'
            '        records = len(parts) >= 3 and parts[0] == "memories" \\\n'
            '            and parts[2] == "memoryRecords"\n'
            '        if method == "POST" and records and len(parts) == 3:\n'
            '            body = json.loads(base64.b64decode(request.get("body") or "") or "{}")\n'
            '            space = body.get("namespace") or ""\n'
            '            if not space.startswith("/summaries/"):\n'
            "                return passing\n"
            '            ok = ".." not in space and space.startswith(_own(request["headers"]))\n'
            '        elif method == "DELETE" and records and len(parts) == 4:\n'
            '            own = _own(request["headers"])\n'
            "            record = MEMORY.get_memory_record(\n"
            "                memoryId=unquote(parts[1]), memoryRecordId=unquote(parts[3])\n"
            '            )["memoryRecord"]\n'
            '            spaces = record.get("namespaces") or []\n'
            "            ok = bool(spaces) and all(n.startswith(own) for n in spaces)\n"
            "        else:\n"
            "            return passing\n"
            "    except Exception:\n"
            "        return _refuse()\n"
            "    return passing if ok else _refuse()\n"
        )
        role = iam.Role(
            self,
            "MemoryGuardRole",
            path=ROLE_PATH,
            description=f"Role of the team-assistant Memory guard, env {self.names.env}",
            assumed_by=iam.ServicePrincipal("lambda.amazonaws.com"),
        )
        # Reads the record a request deletes; no log permission, as the token claims function.
        role.add_to_principal_policy(
            iam.PolicyStatement(
                sid="ReadRecordOwner",
                actions=["bedrock-agentcore:GetMemoryRecord"],
                resources=[self.memory.attr_memory_arn],
            )
        )
        return lambda_.Function(
            self,
            "MemoryGuard",
            function_name=self.names.memory_guard,
            description=f"Checks the owner of summary records, env {self.names.env}",
            runtime=lambda_.Runtime.PYTHON_3_13,
            handler="index.handler",
            code=lambda_.Code.from_inline(source),
            role=role,
            timeout=cdk.Duration.seconds(10),
        )

    def _token_claims(self) -> lambda_.Function:
        """The pre token generation function: adds the user's Memory namespaces to the access
        token as claims (docs/adr/0008).

        Its role has no permission, so it writes no log. An event without a user id gets no
        claims: the Memory gateway then refuses its calls for records.
        """
        source = (
            f"CLAIMS = {claim_templates()!r}\n"
            "\n\n"
            "def handler(event, context):\n"
            '    sub = (event["request"].get("userAttributes") or {}).get("sub")\n'
            "    if not sub:\n"
            "        return event\n"
            '    claims = {name: path.replace("{actorId}", sub) for name, path in CLAIMS.items()}\n'
            '    event["response"] = {\n'
            '        "claimsAndScopeOverrideDetails": {\n'
            '            "accessTokenGeneration": {"claimsToAddOrOverride": claims}\n'
            "        }\n"
            "    }\n"
            "    return event\n"
        )
        role = iam.Role(
            self,
            "TokenClaimsRole",
            path=ROLE_PATH,
            description=f"Role of the team-assistant token claims function, env {self.names.env}",
            assumed_by=iam.ServicePrincipal("lambda.amazonaws.com"),
        )
        return lambda_.Function(
            self,
            "TokenClaims",
            function_name=self.names.token_claims,
            description=f"Adds a user's Memory namespaces to the token, env {self.names.env}",
            runtime=lambda_.Runtime.PYTHON_3_13,
            handler="index.handler",
            code=lambda_.Code.from_inline(source),
            role=role,
        )

    def _users(
        self,
    ) -> tuple[cognito.UserPool, cognito.UserPoolClient, cognito.UserPoolClient]:
        """Who may talk to the agent: a Cognito user pool that issues the JWT (docs/adr/0002)."""
        names = self.names
        pool = cognito.UserPool(
            self,
            "Users",
            user_pool_name=names.user_pool,
            # Essentials: the lowest plan that binds an access token to a resource (the aud
            # claim, RFC 8707).
            feature_plan=cognito.FeaturePlan.ESSENTIALS,
            self_sign_up_enabled=False,
            sign_in_aliases=cognito.SignInAliases(username=True),
            # No e-mail or phone: no messages are sent, so no SES or SNS setup and no cost.
            account_recovery=cognito.AccountRecovery.NONE,
            removal_policy=cdk.RemovalPolicy.DESTROY,
        )
        pool.add_trigger(
            cognito.UserPoolOperation.PRE_TOKEN_GENERATION_CONFIG,
            self._token_claims(),
            # The version that changes access tokens.
            cognito.LambdaVersion.V2_0,
        )
        domain = pool.add_domain(
            "LoginDomain",
            cognito_domain=cognito.CognitoDomainOptions(domain_prefix=names.domain_prefix),
            # Resource binding works only with managed login, not with the classic hosted UI.
            managed_login_version=cognito.ManagedLoginVersion.NEWER_MANAGED_LOGIN,
        )
        client = pool.add_client(
            "CliClient",
            user_pool_client_name=f"{names.user_pool}-cli",
            # A public client (a command-line program cannot keep a secret): authorization code
            # with PKCE only.
            generate_secret=False,
            auth_flows=cognito.AuthFlow(),
            o_auth=cognito.OAuthSettings(
                flows=cognito.OAuthFlows(authorization_code_grant=True),
                scopes=[cognito.OAuthScope.OPENID],
                callback_urls=[CALLBACK_URL, WEB_LOCAL_URL, f"{self.web_url}/"],
                logout_urls=[WEB_LOCAL_URL, f"{self.web_url}/"],
            ),
            supported_identity_providers=[cognito.UserPoolClientIdentityProvider.COGNITO],
            access_token_validity=cdk.Duration.minutes(60),
            id_token_validity=cdk.Duration.minutes(60),
            refresh_token_validity=cdk.Duration.days(1),
            prevent_user_existence_errors=True,
        )
        # Without this property Cognito also allows the password (SRP) and custom flows. No token
        # exchange: that is the exchange client's.
        client.node.default_child.explicit_auth_flows = ["ALLOW_REFRESH_TOKEN_AUTH"]
        # The client the gateway acts as in the token exchange (_exchange_provider): its secret
        # lets only the gateway make that token. Cognito requires the scope allowed for this
        # client, which takes an OAuth flow and a callback address.
        exchange = pool.add_client(
            "ExchangeClient",
            user_pool_client_name=f"{names.user_pool}-exchange",
            generate_secret=True,
            auth_flows=cognito.AuthFlow(),
            o_auth=cognito.OAuthSettings(
                flows=cognito.OAuthFlows(authorization_code_grant=True),
                scopes=[cognito.OAuthScope.OPENID],
                callback_urls=[f"{self.web_url}/"],
            ),
            supported_identity_providers=[cognito.UserPoolClientIdentityProvider.COGNITO],
            # An exchange issues an access token only. 60 minutes: the shortest Cognito takes for a
            # refresh token.
            access_token_validity=cdk.Duration.minutes(60),
            id_token_validity=cdk.Duration.minutes(60),
            refresh_token_validity=cdk.Duration.minutes(60),
            prevent_user_existence_errors=True,
        )
        exchange.node.default_child.explicit_auth_flows = [
            "ALLOW_REFRESH_TOKEN_AUTH",
            "ALLOW_TOKEN_EXCHANGE_IMPERSONATION",
        ]
        # Managed login pages of an app client created by code answer 403 until the client has
        # a style; this one is Cognito's default style, with no settings or assets.
        cognito.CfnManagedLoginBranding(
            self,
            "LoginStyle",
            user_pool_id=pool.user_pool_id,
            client_id=client.user_pool_client_id,
            use_cognito_provided_values=True,
        )
        # The resource a login binds its token to (the aud claim); the URL has no network meaning.
        # The name is set because it defaults to the identifier, and a name may not hold ":" or "/".
        pool.add_resource_server(
            "Audience",
            identifier=names.audience,
            user_pool_resource_server_name=f"{names.user_pool}-audience",
        )
        region = cdk.Stack.of(self).region
        cdk.CfnOutput(self, "UserPoolId", value=pool.user_pool_id)
        cdk.CfnOutput(self, "UserPoolClientId", value=client.user_pool_client_id)
        self.discovery_url = (
            f"https://cognito-idp.{region}.amazonaws.com/{pool.user_pool_id}"
            "/.well-known/openid-configuration"
        )
        cdk.CfnOutput(self, "Audience", value=names.audience)
        cdk.CfnOutput(
            self,
            "LoginDomain",
            value=f"https://{domain.domain_name}.auth.{region}.amazoncognito.com",
        )
        cdk.CfnOutput(self, "ExchangeClientId", value=exchange.user_pool_client_id)
        return pool, client, exchange


def _context(app: cdk.App, key: str) -> str:
    value = app.node.try_get_context(key)
    if not value:
        raise ValueError(f"missing required context: {key} (pass with -c {key}=<value>)")
    return str(value)


def build_app(app: cdk.App) -> cdk.App:
    """Add the stack to ``app``. Context: env, account, region, login_suffix, github_client_id."""
    n = names(
        _context(app, "env"),
        _context(app, "account"),
        _context(app, "region"),
        _context(app, "login_suffix"),
    )
    TeamAssistantStack(
        app,
        n.stack,
        names=n,
        github_client_id=_context(app, "github_client_id"),
        env=cdk.Environment(account=n.account, region=n.region),
        # This project's own CDK bootstrap, not the account's default one (docs/adr/0001).
        synthesizer=cdk.DefaultStackSynthesizer(qualifier=CDK_QUALIFIER),
        permissions_boundary=cdk.PermissionsBoundary.from_name(n.boundary_policy),
    )
    return app
