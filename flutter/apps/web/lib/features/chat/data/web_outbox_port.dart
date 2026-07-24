import 'dart:async';
import 'dart:convert';

import 'package:crypto/crypto.dart';
import 'package:im_core/core.dart';
import 'package:im_shared_features/chat.dart' as shared;

/// Account-scoped, encrypted and indefinitely retryable Web outbox.
class WebOutboxPort implements shared.OutboxPort {
  WebOutboxPort({
    required String accountId,
    required SecureStoragePort storage,
    required bool Function() isOnline,
  })  : _storage = storage,
        _isOnline = isOnline,
        _namespace = _accountNamespace(accountId);

  final SecureStoragePort _storage;
  final bool Function() _isOnline;
  final String _namespace;
  final _eventsController = StreamController<shared.OutboxEvent>.broadcast();
  bool _isRetrying = false;

  String get _indexKey => '$_namespace:index';

  @override
  Stream<shared.OutboxEvent> get events => _eventsController.stream;

  Future<void> initialize() async {
    await _readIndex();
  }

  @override
  Future<void> enqueue(shared.OutboxMessage message) async {
    final existing = await _getByClientMessageId(message.clientMessageId);
    if (existing != null) return;
    await _save(message);
    _eventsController.add(const shared.OutboxEvent(
      type: shared.OutboxEventType.messageAdded,
    ));
  }

  @override
  Future<int> getFailedCount() async {
    return _countWhere(
      (message) => message.status == shared.OutboxMessageStatus.failed,
    );
  }

  @override
  Future<int> getPendingCount() async {
    return _countWhere(
      (message) =>
          message.status == shared.OutboxMessageStatus.pending ||
          message.status == shared.OutboxMessageStatus.retrying,
    );
  }

  @override
  Future<void> retryAllFailed(
    Future<Message?> Function(shared.OutboxMessage message) sender,
  ) async {
    if (_isRetrying || !_isOnline()) return;
    _isRetrying = true;
    _eventsController.add(const shared.OutboxEvent(
      type: shared.OutboxEventType.retryAllStarted,
    ));
    try {
      final toRetry = await _messagesWhere(
        (message) =>
            message.status == shared.OutboxMessageStatus.pending ||
            message.status == shared.OutboxMessageStatus.failed ||
            message.status == shared.OutboxMessageStatus.retrying,
      );
      for (final message in toRetry) {
        if (!_isOnline()) break;
        await _retryOne(message, sender);
      }
    } finally {
      _isRetrying = false;
      _eventsController.add(const shared.OutboxEvent(
        type: shared.OutboxEventType.retryAllCompleted,
      ));
    }
  }

  @override
  Future<void> clearAll() async {
    final index = await _readIndex();
    for (final id in index) {
      await _storage.delete(_messageKey(id));
    }
    await _storage.delete(_indexKey);
  }

  Future<void> dispose() => _eventsController.close();

  Future<void> _retryOne(
    shared.OutboxMessage message,
    Future<Message?> Function(shared.OutboxMessage message) sender,
  ) async {
    final retrying = message.copyWith(
      status: shared.OutboxMessageStatus.retrying,
      retryCount: message.retryCount + 1,
      lastRetryAt: DateTime.now().toIso8601String(),
    );
    await _save(retrying);
    _eventsController.add(const shared.OutboxEvent(
      type: shared.OutboxEventType.messageRetrying,
    ));

    try {
      final sent = await sender(retrying);
      if (sent == null) {
        throw StateError('outbox sender returned null');
      }
      await _delete(retrying.id);
      _eventsController.add(shared.OutboxEvent(
        type: shared.OutboxEventType.messageSent,
        message: sent,
      ));
    } catch (error) {
      final failed = retrying.copyWith(
        status: shared.OutboxMessageStatus.failed,
        lastError: shared.RetryableErrorClassifier.safeErrorCode(error),
      );
      await _save(failed);
      _eventsController.add(const shared.OutboxEvent(
        type: shared.OutboxEventType.messageFailed,
      ));
    }
  }

  Future<void> _save(shared.OutboxMessage message) async {
    await _storage.write(_messageKey(message.id), jsonEncode(message.toMap()));
    final index = await _readIndex();
    if (index.add(message.id)) await _writeIndex(index);
  }

  Future<void> _delete(String id) async {
    await _storage.delete(_messageKey(id));
    final index = await _readIndex();
    if (index.remove(id)) await _writeIndex(index);
  }

  Future<shared.OutboxMessage?> _getByClientMessageId(
    String clientMessageId,
  ) async {
    final messages = await _messagesWhere(
      (message) =>
          message.clientMessageId == clientMessageId &&
          message.status != shared.OutboxMessageStatus.sent,
    );
    return messages.isEmpty ? null : messages.first;
  }

  Future<int> _countWhere(
    bool Function(shared.OutboxMessage) predicate,
  ) async {
    return (await _messagesWhere(predicate)).length;
  }

  Future<List<shared.OutboxMessage>> _messagesWhere(
    bool Function(shared.OutboxMessage message) predicate,
  ) async {
    final messages = <shared.OutboxMessage>[];
    for (final id in await _readIndex()) {
      final raw = await _storage.read(_messageKey(id));
      if (raw == null) continue;
      try {
        final decoded = jsonDecode(raw);
        if (decoded is! Map) continue;
        final message = shared.OutboxMessage.fromMap(
          decoded.map((key, value) => MapEntry('$key', value)),
        );
        if (predicate(message)) messages.add(message);
      } catch (_) {
        // Ignore a corrupt record without exposing its contents.
      }
    }
    messages.sort((a, b) => (a.createdAt ?? '').compareTo(b.createdAt ?? ''));
    return messages;
  }

  Future<Set<String>> _readIndex() async {
    final raw = await _storage.read(_indexKey);
    if (raw == null || raw.isEmpty) return <String>{};
    try {
      final decoded = jsonDecode(raw);
      if (decoded is! List || decoded.any((value) => value is! String)) {
        return <String>{};
      }
      return decoded.cast<String>().toSet();
    } catch (_) {
      return <String>{};
    }
  }

  Future<void> _writeIndex(Set<String> index) {
    final values = index.toList()..sort();
    return _storage.write(_indexKey, jsonEncode(values));
  }

  String _messageKey(String id) {
    return '$_namespace:item:${sha256.convert(utf8.encode(id))}';
  }

  static String _accountNamespace(String accountId) {
    final normalized = accountId.trim();
    if (normalized.isEmpty) {
      throw ArgumentError.value(accountId, 'accountId', 'must not be empty');
    }
    return 'im:outbox:web:${sha256.convert(utf8.encode(normalized))}';
  }
}
