# 0005. Web page as static files on S3 behind CloudFront

Status: accepted

## Context

The demonstration needs a browser page for the users that the operator creates. The page
calls the agent through the gateway, as `make chat` does, so the page needs no server. The
project has no domain of its own and accepts no fixed monthly fee. `make destroy` must
delete every resource.

## Decision

- **Private S3 bucket behind 1 CloudFront distribution**, with origin access control and
  the `*.cloudfront.net` name. The resources are part of the environment's stack, so the
  user pool and the Runtime receive the page's address without a cross-stack reference.
- **Upload with `aws s3 sync`**, followed by 1 CloudFront invalidation. `make destroy` empties the
  bucket before it deletes the stack.
- **Security headers in 2 places.** The CloudFront response headers policy holds no
  environment-specific value. A CSP meta tag, written into each HTML file at upload, lists
  the gateway and the login domain in `connect-src`. The addresses cannot be part of the
  header policy: the distribution would depend on the gateway, the gateway on the login
  client, and the login client on the distribution's address.
- **1 build for every environment.** The page reads `config.json`, which is written at
  upload.
- **Page toolchain: TypeScript, Vite, Vitest, markdown-it.** Fonts are bundled. The
  constraint "AWS-maintained components" applies to the agent, not to the page.

## Rejected alternatives

- **Amplify Hosting:** an additional service and deployment model for a small set of
  static files.
- **S3 website hosting:** website endpoints serve HTTP only.
- **CDK `BucketDeployment` and `autoDeleteObjects`:** each adds a Lambda function and a
  role to copy or delete a small set of files.

## Consequences

- Creation and deletion of a distribution add several minutes to the first deployment and
  to `make destroy`.
- The page is developed against a mock agent in the Vite development server.
