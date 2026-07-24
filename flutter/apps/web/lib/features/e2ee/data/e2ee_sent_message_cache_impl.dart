import 'dart:convert';

import 'package:crypto/crypto.dart';
import 'package:im_core/core.dart';
import 'e2ee_sent_message_cache.dart';

/// Account-scoped encrypted storage for the Web sent-message plaintext cache.
class SecureSentMessageCacheStorage implements SentMessageCacheStorage {
  SecureSentMessageCacheStorage({
    required String accountId,
    required SecureStoragePort storage,
  })  : _storage = storage,
        _namespace = _accountNamespace(accountId);

  final SecureStoragePort _storage;
  final String _namespace;

  String get _indexKey => '$_namespace:sent:index';

  @override
  Future<void> write(String key, Map<String, dynamic> value) async {
    await _storage.write(_storageKey(key), jsonEncode(value));
    final index = await _readIndex();
    if (index.add(key)) await _writeIndex(index);
  }

  @override
  Future<Map<String, dynamic>?> read(String key) async {
    final raw = await _storage.read(_storageKey(key));
    if (raw == null) return null;
    try {
      final value = jsonDecode(raw);
      if (value is! Map) return null;
      return value.map((field, item) => MapEntry('$field', item));
    } catch (_) {
      return null;
    }
  }

  @override
  Future<void> delete(String key) async {
    await _storage.delete(_storageKey(key));
    final index = await _readIndex();
    if (index.remove(key)) await _writeIndex(index);
  }

  @override
  Future<void> clearAll() async {
    final index = await _readIndex();
    for (final key in index) {
      await _storage.delete(_storageKey(key));
    }
    await _storage.delete(_indexKey);
  }

  @override
  Future<void> deleteBySession(String e2eeSessionId) async {
    for (final key in await _readIndex()) {
      final value = await read(key);
      if (value?['e2eeSessionId'] == e2eeSessionId) {
        await delete(key);
      }
    }
  }

  @override
  Future<List<String>> getAllKeys() async {
    final keys = (await _readIndex()).toList()..sort();
    return keys;
  }

  Future<Set<String>> _readIndex() async {
    final raw = await _storage.read(_indexKey);
    if (raw == null || raw.isEmpty) return <String>{};
    try {
      final value = jsonDecode(raw);
      if (value is! List || value.any((item) => item is! String)) {
        return <String>{};
      }
      return value.cast<String>().toSet();
    } catch (_) {
      return <String>{};
    }
  }

  Future<void> _writeIndex(Set<String> index) {
    final keys = index.toList()..sort();
    return _storage.write(_indexKey, jsonEncode(keys));
  }

  String _storageKey(String logicalKey) {
    final digest = sha256.convert(utf8.encode(logicalKey));
    return '$_namespace:sent:item:$digest';
  }

  static String _accountNamespace(String accountId) {
    final normalized = accountId.trim();
    if (normalized.isEmpty) {
      throw ArgumentError.value(accountId, 'accountId', 'must not be empty');
    }
    return 'im:e2ee:web:${sha256.convert(utf8.encode(normalized))}';
  }
}
