import 'package:flutter/material.dart';

/// Minimal app shown when a critical startup dependency fails.
///
/// Used by desktop main() when the Rust bridge cannot be initialized. The full
/// provider / app tree is intentionally avoided because subsequent providers
/// may depend on the failed component.
class FatalStartupApp extends StatefulWidget {
  const FatalStartupApp({
    super.key,
    required this.title,
    required this.message,
    this.onRetry,
    this.onExportDiagnostics,
    this.repairInstructions =
        '请先使用安装包的“修复”功能；若问题仍然存在，请重新安装客户端。',
  });

  final String title;
  final String message;
  final Future<void> Function()? onRetry;
  final Future<String> Function()? onExportDiagnostics;
  final String repairInstructions;

  @override
  State<FatalStartupApp> createState() => _FatalStartupAppState();
}

class _FatalStartupAppState extends State<FatalStartupApp> {
  bool _retrying = false;
  bool _exporting = false;
  String? _status;

  Future<void> _retry() async {
    final retry = widget.onRetry;
    if (retry == null || _retrying) return;
    setState(() {
      _retrying = true;
      _status = null;
    });
    try {
      await retry();
    } catch (_) {
      if (mounted) setState(() => _status = '重试失败，请执行安装修复。');
    } finally {
      if (mounted) setState(() => _retrying = false);
    }
  }

  Future<void> _exportDiagnostics() async {
    final exporter = widget.onExportDiagnostics;
    if (exporter == null || _exporting) return;
    setState(() {
      _exporting = true;
      _status = null;
    });
    try {
      final fileName = await exporter();
      if (mounted) setState(() => _status = '诊断已导出：$fileName');
    } catch (_) {
      if (mounted) setState(() => _status = '诊断导出失败，请联系管理员。');
    } finally {
      if (mounted) setState(() => _exporting = false);
    }
  }

  @override
  Widget build(BuildContext context) {
    return MaterialApp(
      home: Scaffold(
        body: Center(
          child: ConstrainedBox(
            constraints: const BoxConstraints(maxWidth: 480),
            child: Padding(
              padding: const EdgeInsets.all(24),
              child: Column(
                mainAxisAlignment: MainAxisAlignment.center,
                crossAxisAlignment: CrossAxisAlignment.start,
                children: [
                  Text(
                    widget.title,
                    style: Theme.of(context).textTheme.headlineSmall,
                  ),
                  const SizedBox(height: 16),
                  Text(widget.message),
                  const SizedBox(height: 24),
                  Text(
                    '安装修复',
                    style: Theme.of(context).textTheme.titleMedium,
                  ),
                  const SizedBox(height: 8),
                  Text(widget.repairInstructions),
                  if (widget.onRetry != null ||
                      widget.onExportDiagnostics != null) ...[
                    const SizedBox(height: 24),
                    Wrap(
                      spacing: 12,
                      runSpacing: 12,
                      children: [
                        if (widget.onRetry != null)
                          FilledButton.icon(
                            key: const ValueKey('startup-retry'),
                            onPressed: _retrying ? null : _retry,
                            icon: _retrying
                                ? const SizedBox.square(
                                    dimension: 16,
                                    child: CircularProgressIndicator(
                                      strokeWidth: 2,
                                    ),
                                  )
                                : const Icon(Icons.refresh),
                            label: const Text('重试'),
                          ),
                        if (widget.onExportDiagnostics != null)
                          OutlinedButton.icon(
                            key: const ValueKey('startup-export-diagnostics'),
                            onPressed:
                                _exporting ? null : _exportDiagnostics,
                            icon: const Icon(Icons.download_outlined),
                            label: const Text('导出诊断'),
                          ),
                      ],
                    ),
                  ],
                  if (_status != null) ...[
                    const SizedBox(height: 16),
                    Semantics(
                      liveRegion: true,
                      child: Text(_status!),
                    ),
                  ],
                ],
              ),
            ),
          ),
        ),
      ),
    );
  }
}
