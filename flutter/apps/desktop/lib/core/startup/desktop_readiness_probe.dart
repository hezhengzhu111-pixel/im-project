import 'dart:convert';
import 'dart:io';

class DesktopReadinessProbe {
  static const environmentKey = 'IM_DESKTOP_READINESS_FILE';

  static Future<void> publish({
    required String environment,
    required String endpointId,
    required int bridgeApiVersion,
    Map<String, String>? processEnvironment,
    int? currentProcessId,
  }) async {
    final outputPath =
        (processEnvironment ?? Platform.environment)[environmentKey];
    if (outputPath == null || outputPath.isEmpty) return;
    final separator = Platform.pathSeparator;
    final filename = outputPath.split(separator).last;
    if (!filename.startsWith('im-desktop-readiness-') ||
        !filename.endsWith('.json')) {
      throw const FileSystemException('invalid readiness probe path');
    }

    final output = File(outputPath);
    await output.create(exclusive: true);
    await output.writeAsString(
      '${jsonEncode({
            'schemaVersion': 1,
            'processId': currentProcessId ?? pid,
            'uiReady': true,
            'bridgeApiVersion': bridgeApiVersion,
            'environment': environment,
            'endpointId': endpointId,
          })}\n',
      flush: true,
    );
  }
}
