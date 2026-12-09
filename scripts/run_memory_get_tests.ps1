$ErrorActionPreference = "Stop"
. (Join-Path $PSScriptRoot "Resolve-MemoryTestPython.ps1")
Invoke-MemoryPytestFile -TestPath "tests/memory_server/test_security_and_get.py"
