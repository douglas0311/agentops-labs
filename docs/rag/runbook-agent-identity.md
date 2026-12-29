# Runbook: an AWS identity for an agent (example: the investigator)

**Why this exists.** Each agent that calls AWS gets its **own IAM user** with permission for **one thing**, and its code refuses to run with any other identity (Sal: `sal-judge`; investigator: `investigator`). If an agent misbehaves, the worst case is a few cents of model calls, not the account. The user lives outside Terraform and is created by hand, with an admin profile, by a person. **An agent never creates or changes its own permissions.**

**Never** paste an access key in a chat, a file of the repo or a ticket. The steps below write the key straight into `~/.aws` without printing it.

## 0. Variables (change these, nothing else)

```bash
ADMIN_PROFILE=default                      # an admin profile, used only for these steps
AGENT_USER=investigator                    # IAM user name; the agent's code expects user/<this>
AGENT_PROFILE=investigator                 # local AWS CLI profile that will hold the key
REGION=us-east-1                           # source Region of the inference profile
MODEL_PROFILE_ID=us.anthropic.claude-haiku-4-5-20251001-v1:0   # the inference profile the agent calls
FOUNDATION_MODEL_ID=anthropic.claude-haiku-4-5-20251001-v1:0   # the model behind that profile
DENIED_MODEL_ID=us.anthropic.claude-sonnet-4-6                 # a model the agent must NOT be able to call (step 6)
```
Changing the model of an agent means changing `MODEL_PROFILE_ID` and `FOUNDATION_MODEL_ID` and running step 3 again (it replaces the policy). Write the change down in `decisions.md`.

## 1. Check who you are
```bash
aws sts get-caller-identity --profile $ADMIN_PROFILE
```
**Expected:** your admin user. If the session expired, sign in the way you usually do and repeat.

## 2. Create the user (no console access, programmatic only)
```bash
aws iam create-user --user-name $AGENT_USER --profile $ADMIN_PROFILE
```
**Why:** one identity per agent, so its permissions and its cost can be told apart.

## 3. Write and attach the policy
The file goes to `/tmp` because it carries the account number, which must not enter the repo.
```bash
ACCOUNT=$(aws sts get-caller-identity --query Account --output text --profile $ADMIN_PROFILE)
cat > /tmp/agent-bedrock.json <<EOF
{
  "Version": "2012-10-17",
  "Statement": [
    {
      "Sid": "InvokeTheProfileOnly",
      "Effect": "Allow",
      "Action": "bedrock:InvokeModel",
      "Resource": "arn:aws:bedrock:${REGION}:${ACCOUNT}:inference-profile/${MODEL_PROFILE_ID}"
    },
    {
      "Sid": "ModelOnlyThroughThatProfile",
      "Effect": "Allow",
      "Action": "bedrock:InvokeModel",
      "Resource": "arn:aws:bedrock:*::foundation-model/${FOUNDATION_MODEL_ID}",
      "Condition": {
        "ArnLike": {
          "bedrock:InferenceProfileArn": "arn:aws:bedrock:${REGION}:${ACCOUNT}:inference-profile/${MODEL_PROFILE_ID}"
        }
      }
    }
  ]
}
EOF
aws iam put-user-policy --user-name $AGENT_USER --policy-name AgentBedrockInvoke \
  --policy-document file:///tmp/agent-bedrock.json --profile $ADMIN_PROFILE
```
**Why two statements:** with a cross-Region inference profile, Bedrock checks the profile (in your Region) and the model (in the Region it routes to). The second statement says "that model, but only through that profile". `bedrock:InvokeModel` also covers the `converse` API.

## 4. Create the key straight into a local profile (it is never printed)
```bash
read AKID SECRET < <(aws iam create-access-key --user-name $AGENT_USER \
  --query 'AccessKey.[AccessKeyId,SecretAccessKey]' --output text --profile $ADMIN_PROFILE)
aws configure set aws_access_key_id "$AKID" --profile $AGENT_PROFILE
aws configure set aws_secret_access_key "$SECRET" --profile $AGENT_PROFILE
aws configure set region $REGION --profile $AGENT_PROFILE
unset AKID SECRET
rm /tmp/agent-bedrock.json
```
**Why:** the key exists only in `~/.aws`, which never goes to Git. A user can hold at most two keys, which is what allows a rotation (step 7).

## 5. Verify it can do its job
```bash
aws sts get-caller-identity --profile $AGENT_PROFILE
```
**Expected:** the ARN ends in `user/<AGENT_USER>`.
```bash
aws bedrock-runtime converse --profile $AGENT_PROFILE --region $REGION --model-id $MODEL_PROFILE_ID \
  --messages '[{"role":"user","content":[{"text":"Reply with the single word: ok"}]}]' \
  --query 'output.message.content[0].text' --output text
```
**Expected:** `ok`. Costs a fraction of a cent.

## 6. Verify it can do **nothing else** (the important one)
Both commands **must fail** with `AccessDenied`:
```bash
aws s3 ls --profile $AGENT_PROFILE
aws bedrock-runtime converse --profile $AGENT_PROFILE --region $REGION --model-id $DENIED_MODEL_ID \
  --messages '[{"role":"user","content":[{"text":"hi"}]}]'
```
**Why:** a policy that allows the right thing and also everything else would pass step 5 as well. If either command works, stop and fix the policy before running the agent.

## 7. Rotate the key (when it is old, or if it may have leaked)
```bash
aws iam list-access-keys --user-name $AGENT_USER --profile $ADMIN_PROFILE
```
Repeat step 4 (the second key goes into the same local profile), run step 5, then delete the old key with `aws iam delete-access-key --user-name $AGENT_USER --access-key-id <OLD_KEY_ID> --profile $ADMIN_PROFILE`. The key **id** is not a secret; the secret key never leaves `~/.aws`.

## 8. Remove the identity (when the agent is retired)
```bash
aws iam delete-access-key --user-name $AGENT_USER --access-key-id <KEY_ID> --profile $ADMIN_PROFILE
aws iam delete-user-policy --user-name $AGENT_USER --policy-name AgentBedrockInvoke --profile $ADMIN_PROFILE
aws iam delete-user --user-name $AGENT_USER --profile $ADMIN_PROFILE
aws configure --profile $AGENT_PROFILE   # then remove the profile from ~/.aws/credentials and ~/.aws/config by hand
```

## Limits (said plainly)
- The key is **long-lived**. Rotate it and, later, replace it with short-lived credentials.
- The policy limits **what** the agent can call, not **how much**. The cost cap is in the agent's code (8 tool calls per case, 1,500 output tokens per call) and in the account budget alerts.
- This runbook is for agents that run from a person's machine. An agent that runs in AWS gets a role, not a user.
