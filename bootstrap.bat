@echo off
setlocal

set REGION=us-east-1
set TABLE=research-agent-tf-locks

rem S3 bucket names are global across all AWS accounts, so append the account ID to make it unique.
for /f "delims=" %%A in ('aws sts get-caller-identity --query Account --output text') do set ACCOUNT_ID=%%A
if "%ACCOUNT_ID%"=="" (
    echo ERROR: Could not read your AWS account ID. Run "aws configure" first.
    exit /b 1
)
set BUCKET=research-agent-tfstate-%ACCOUNT_ID%

echo AWS account : %ACCOUNT_ID%
echo Creating S3 bucket: %BUCKET% in region: %REGION%

aws s3api head-bucket --bucket %BUCKET% >nul 2>nul
if %errorlevel% equ 0 (
    echo Bucket already exists in your account, continuing.
) else (
    aws s3api create-bucket --bucket %BUCKET% --region %REGION%
    if errorlevel 1 (
        echo ERROR: Could not create bucket %BUCKET%. It may be owned by another account, or your IAM user lacks s3:CreateBucket.
        exit /b 1
    )
    echo Bucket created.
)

echo Enabling versioning...
aws s3api put-bucket-versioning --bucket %BUCKET% --versioning-configuration Status=Enabled
if errorlevel 1 goto :s3fail

echo Blocking public access...
aws s3api put-public-access-block --bucket %BUCKET% --public-access-block-configuration BlockPublicAcls=true,IgnorePublicAcls=true,BlockPublicPolicy=true,RestrictPublicBuckets=true
if errorlevel 1 goto :s3fail

echo Enabling server-side encryption...
aws s3api put-bucket-encryption --bucket %BUCKET% --server-side-encryption-configuration "{\"Rules\":[{\"ApplyServerSideEncryptionByDefault\":{\"SSEAlgorithm\":\"AES256\"}}]}"
if errorlevel 1 goto :s3fail

echo Creating DynamoDB table for state locking: %TABLE%
aws dynamodb describe-table --table-name %TABLE% --region %REGION% >nul 2>nul
if %errorlevel% equ 0 (
    echo DynamoDB table already exists, continuing.
) else (
    aws dynamodb create-table --table-name %TABLE% --attribute-definitions AttributeName=LockID,AttributeType=S --key-schema AttributeName=LockID,KeyType=HASH --billing-mode PAY_PER_REQUEST --region %REGION% >nul
    if errorlevel 1 (
        echo ERROR: Could not create DynamoDB table %TABLE%.
        exit /b 1
    )
    echo DynamoDB table created.
)

echo.
echo Bootstrap complete.
echo   S3 bucket  : %BUCKET% (versioned, encrypted, private)
echo   DynamoDB   : %TABLE% (state locking)
echo.
rem Write the account-specific bucket name to a gitignored file so it stays out of the repo
> "%~dp0terraform\backend.hcl" echo bucket = "%BUCKET%"
echo Wrote terraform\backend.hcl
echo Next step: cd terraform  then  terraform init -backend-config=backend.hcl  then  terraform apply
endlocal
exit /b 0

:s3fail
echo ERROR: Could not configure bucket %BUCKET%. Check that your IAM user has s3:PutBucket* permissions.
exit /b 1
