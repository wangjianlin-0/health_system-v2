@echo off
setlocal
pushd "%~dp0"
if not defined VSCMD_VER call "%ProgramFiles%\Microsoft Visual Studio\2022\Community\VC\Auxiliary\Build\vcvars64.bat"
cl /nologo /std:c++17 /O2 /MT /arch:AVX512 /LD kernel.cpp /link /Brepro /OUT:h27.dll
popd
