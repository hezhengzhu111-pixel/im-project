import 'dart:io';
import 'package:flutter/foundation.dart';
import 'package:im_core/core.dart';
import 'package:path_provider/path_provider.dart';
import 'error_sanitizer.dart';

/// Desktop-specific logger that outputs to both console and file.
///
/// - `debug`/`info` only output in debug mode (kDebugMode).
/// - `warn`/`error` always output.
/// - `error` sanitizes the error before reporting to [ErrorReporterPort].
/// - All logs are written to a file in the application documents directory.
class AppLogger {
  factory AppLogger() =>
      _instance ??= AppLogger._('im', null, ErrorSanitizer());

  AppLogger._(this._tag, this._errorReporter, this._sanitizer);

  final String _tag;
  final ErrorReporterPort? _errorReporter;
  final ErrorSanitizer _sanitizer;
  static AppLogger? _instance;
  static IOSink? _logSink;

  /// Initialize with an [ErrorReporterPort] for structured error capture.
  static Future<void> init({
    String tag = 'im',
    ErrorReporterPort? errorReporter,
    ErrorSanitizer? sanitizer,
  }) async {
    final previousSink = _logSink;
    _logSink = null;
    if (previousSink != null) {
      try {
        await previousSink.flush();
        await previousSink.close();
      } catch (_) {
        // A failed previous sink must not prevent startup retry.
      }
    }
    _instance = AppLogger._(
      tag,
      errorReporter,
      sanitizer ?? ErrorSanitizer(),
    );
    await _initLogFile();
  }

  static Future<void> _initLogFile() async {
    try {
      final diagnosticPath =
          Platform.environment['IM_DESKTOP_DIAGNOSTIC_LOG_FILE']?.trim();
      final File logFile;
      if (diagnosticPath != null && diagnosticPath.isNotEmpty) {
        logFile = File(diagnosticPath);
      } else {
        final directory = await getApplicationSupportDirectory();
        logFile = File('${directory.path}/logs/app.log');
      }
      final logDir = logFile.parent;
      if (!await logDir.exists()) {
        await logDir.create(recursive: true);
      }
      final logSink = logFile.openWrite(mode: FileMode.append);
      _logSink = logSink;
      logSink.writeln('=== Session started at ${DateTime.now()} ===');
      await logSink.flush();
    } catch (e) {
      // If we can't create log file, continue without file logging
      debugPrint('Failed to initialize log file: $e');
    }
  }

  void debug(String message) {
    if (!kDebugMode) return;
    final logMessage = '[$_tag:debug] $message';
    debugPrint(logMessage);
    _writeToFile(logMessage);
  }

  void info(String message) {
    if (!kDebugMode) return;
    final logMessage = '[$_tag:info] $message';
    debugPrint(logMessage);
    _writeToFile(logMessage);
  }

  void warn(String message, [Object? error, StackTrace? stackTrace]) {
    final logMessage = '[$_tag:warn] $message';
    debugPrint(logMessage);
    _writeToFile(logMessage);

    if (error != null) {
      final sanitized = _sanitizer.sanitize(error, stackTrace);
      final detailMessage =
          '[$_tag:warn] detail (type: ${sanitized.errorType}) '
          ': ${sanitized.safeMessage}';
      debugPrint(detailMessage);
      _writeToFile(detailMessage);

      if (sanitized.stackTrace != null) {
        final stackMessage = '[$_tag:warn] stack: ${sanitized.stackTrace}';
        debugPrint(stackMessage);
        _writeToFile(stackMessage);
      }
    } else if (stackTrace != null) {
      final sanitized = _sanitizer.sanitize(Exception(''), stackTrace);
      if (sanitized.stackTrace != null) {
        final stackMessage = '[$_tag:warn] stack: ${sanitized.stackTrace}';
        debugPrint(stackMessage);
        _writeToFile(stackMessage);
      }
    }
  }

  void error(
    String message,
    Object error, [
    StackTrace? stackTrace,
    String? category,
  ]) {
    final sanitized = _sanitizer.sanitize(
      error,
      stackTrace,
      category: category,
    );
    final logMessage =
        '[$_tag:error] $message '
        '(type: ${sanitized.errorType}, category: ${sanitized.category}) '
        ': ${sanitized.safeMessage}';
    debugPrint(logMessage);
    _writeToFile(logMessage);

    if (sanitized.stackTrace != null) {
      final stackMessage = '[$_tag:error] stack: ${sanitized.stackTrace}';
      debugPrint(stackMessage);
      _writeToFile(stackMessage);
    }

    _errorReporter?.reportError(sanitized);
  }

  void _writeToFile(String message) {
    final logSink = _logSink;
    if (logSink != null) {
      try {
        logSink.writeln('${DateTime.now()} $message');
        logSink.flush();
      } catch (_) {
        // Ignore file write errors
      }
    }
  }

  /// Close the log file sink.
  static Future<void> dispose() async {
    await _logSink?.flush();
    await _logSink?.close();
    _logSink = null;
  }
}
