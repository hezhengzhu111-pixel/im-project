import 'dart:io';

class DesktopRustBridgeStartup {
  DesktopRustBridgeStartup({
    required Future<void> Function() initialize,
    required Future<Map<String, dynamic>> Function(int count) selfTest,
    bool? requireDllCheck,
    String? executablePath,
    bool Function(String path)? fileExists,
  })  : _initialize = initialize,
        _selfTest = selfTest,
        _requireDllCheck = requireDllCheck ?? Platform.isWindows,
        _executablePath = executablePath ?? Platform.resolvedExecutable,
        _fileExists = fileExists ?? ((path) => File(path).existsSync());

  static const expectedApiVersion = 1;

  final Future<void> Function() _initialize;
  final Future<Map<String, dynamic>> Function(int count) _selfTest;
  final bool _requireDllCheck;
  final String _executablePath;
  final bool Function(String path) _fileExists;

  String get libraryPath {
    final slash = _executablePath.lastIndexOf('/');
    final backslash = _executablePath.lastIndexOf(r'\');
    final lastSeparator = slash > backslash ? slash : backslash;
    final separator = lastSeparator < 0
        ? Platform.pathSeparator
        : _executablePath.substring(lastSeparator, lastSeparator + 1);
    final directory = lastSeparator < 0
        ? '.'
        : _executablePath.substring(0, lastSeparator);
    return '$directory${separator}im_rust_bridge.dll';
  }

  Future<void> verify() async {
    if (_requireDllCheck && !_fileExists(libraryPath)) {
      throw const DesktopRustBridgeStartupException('bridge_dll_missing');
    }
    await _initialize();
    final result = await _selfTest(1);
    if (result['bridge_api_version'] != expectedApiVersion) {
      throw const DesktopRustBridgeStartupException(
        'bridge_api_version_mismatch',
      );
    }
    final publicBundle = result['public_bundle'];
    if (publicBundle is! Map<String, dynamic> ||
        publicBundle['one_time_pre_keys'] is! List) {
      throw const DesktopRustBridgeStartupException('bridge_self_test_failed');
    }
  }
}

class DesktopRustBridgeStartupException implements Exception {
  const DesktopRustBridgeStartupException(this.code);

  final String code;

  @override
  String toString() => code;
}
