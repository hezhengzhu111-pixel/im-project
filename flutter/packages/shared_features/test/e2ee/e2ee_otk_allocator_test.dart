import 'package:flutter_test/flutter_test.dart';
import 'package:im_shared_features/e2ee.dart';

void main() {
  group('E2eeOtkAllocator', () {
    test('allocates above every previously published ID', () {
      final batch = E2eeOtkAllocator.allocate(
        freshPrivatePairs: [
          {'id': 1, 'key_pair_bincode': 'private-a'},
          {'id': 2, 'key_pair_bincode': 'private-b'},
        ],
        freshPublicKeys: [
          {'id': 1, 'key': 'public-a'},
          {'id': 2, 'key': 'public-b'},
        ],
        existingPrivateIds: const [98, 99],
        publishedIds: const [1, 2, 100],
      );

      expect(batch.privatePairs, [
        {'id': 101, 'key_pair_bincode': 'private-a'},
        {'id': 102, 'key_pair_bincode': 'private-b'},
      ]);
      expect(batch.publicKeys, [
        {'id': 101, 'key': 'public-a'},
        {'id': 102, 'key': 'public-b'},
      ]);
      expect(batch.publishedIds, [1, 2, 98, 99, 100, 101, 102]);
    });

    test('rejects private and public batches that do not match', () {
      expect(
        () => E2eeOtkAllocator.allocate(
          freshPrivatePairs: const [
            {'id': 1, 'key_pair_bincode': 'private-a'},
          ],
          freshPublicKeys: const [
            {'id': 2, 'key': 'public-b'},
          ],
          existingPrivateIds: const [],
          publishedIds: const [],
        ),
        throwsFormatException,
      );
    });

    test('rejects duplicate generated public IDs', () {
      expect(
        () => E2eeOtkAllocator.allocate(
          freshPrivatePairs: const [
            {'id': 1, 'key_pair_bincode': 'private-a'},
            {'id': 2, 'key_pair_bincode': 'private-b'},
          ],
          freshPublicKeys: const [
            {'id': 1, 'key': 'public-a'},
            {'id': 1, 'key': 'public-b'},
          ],
          existingPrivateIds: const [],
          publishedIds: const [],
        ),
        throwsFormatException,
      );
    });

    test('fails closed when the signed backend ID space is exhausted', () {
      expect(
        () => E2eeOtkAllocator.allocate(
          freshPrivatePairs: const [
            {'id': 1, 'key_pair_bincode': 'private-a'},
          ],
          freshPublicKeys: const [
            {'id': 1, 'key': 'public-a'},
          ],
          existingPrivateIds: const [E2eeOtkAllocator.maxPreKeyId],
          publishedIds: const [],
        ),
        throwsStateError,
      );
    });
  });
}
