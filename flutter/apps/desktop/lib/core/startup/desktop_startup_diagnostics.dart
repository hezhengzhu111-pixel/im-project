import 'dart:convert';
import 'dart:io';

import 'package:path_provider/path_provider.dart';

class DesktopStartupDiagnostics {
  DesktopStartupDiagnostics({
    required this.environment,
    required this.endpointId,
    required this.buildVersion,
    required this.buildCommit,
    required this.bridgeApiVersion,
    Future<Directory?> Function()? directoryResolver,
    DateTime Function()? now,
  })  : _directoryResolver = directoryResolver ?? getDownloadsDirectory,
        _now = now ?? (() => DateTime.now().toUtc());

  final String environment;
  final String endpointId;
  final String buildVersion;
  final String buildCommit;
  final int bridgeApiVersion;
  final Future<Directory?> Function() _directoryResolver;
  final DateTime Function() _now;

  Future<String> export({required String failureCode}) async {
    if (!RegExp(r'^[a-z0-9_]{3,64}$').hasMatch(failureCode)) {
      throw const FormatException('invalid_failure_code');
    }
    final directory = await _directoryResolver();
    if (directory == null) throw const FileSystemException('no_export_dir');
    await directory.create(recursive: true);
    final generatedAt = _now();
    String twoDigits(int value) => value.toString().padLeft(2, '0');
    final timestamp = '${generatedAt.year.toString().padLeft(4, '0')}'
        '${twoDigits(generatedAt.month)}${twoDigits(generatedAt.day)}T'
        '${twoDigits(generatedAt.hour)}${twoDigits(generatedAt.minute)}'
        '${twoDigits(generatedAt.second)}';
    final fileName = 'client-startup-diagnostics-$timestamp.json';
    final separator = Platform.pathSeparator;
    final file = File('${directory.path}$separator$fileName');
    final payload = <String, Object>{
      'schemaVersion': 1,
      'generatedAt': generatedAt.toIso8601String(),
      'failureCode': failureCode,
      'environment': _safeIdentifier(environment, fallback: 'unknown'),
      'endpointId': _safeIdentifier(endpointId, fallback: 'unconfigured'),
      'buildVersion': _safeVersion(buildVersion),
      'buildCommit': _safeCommit(buildCommit),
      'bridgeExpectedApiVersion': bridgeApiVersion,
      'repairAction': 'run_installer_repair_or_reinstall',
    };
    await file.writeAsString(
      '${const JsonEncoder.withIndent('  ').convert(payload)}\n',
      flush: true,
    );
    return fileName;
  }

  String _safeIdentifier(String value, {required String fallback}) {
    return RegExp(r'^[A-Za-z0-9._:-]{1,64}$').hasMatch(value)
        ? value
        : fallback;
  }

  String _safeVersion(String value) {
    return RegExp(r'^[0-9A-Za-z.+_-]{1,64}$').hasMatch(value)
        ? value
        : 'unknown';
  }

  String _safeCommit(String value) {
    return RegExp(r'^[0-9a-fA-F]{7,64}$').hasMatch(value)
        ? value.toLowerCase()
        : 'unknown';
  }
}
