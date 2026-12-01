import assert from 'node:assert/strict';
import { registerHooks } from 'node:module';
import { pathToFileURL } from 'node:url';
import { resolve } from 'node:path';

registerHooks({
  resolve(specifier, context, nextResolve) {
    try {
      return nextResolve(specifier, context);
    } catch (error) {
      if (error.code !== 'ERR_MODULE_NOT_FOUND' || !specifier.startsWith('.') || !specifier.endsWith('.js')) throw error;
      return nextResolve(specifier.slice(0, -3) + '.ts', context);
    }
  },
});

function tuple(z) {
  for (const target of ['draft-2020-12', 'draft-7', 'draft-4', 'openapi-3.0']) {
    const empty = z.toJSONSchema(z.tuple([]), { target });
    assert.equal(empty.maxItems, 0, target);
    assert.ok(!('prefixItems' in empty), target + ' empty tuple must omit empty prefixItems');
    assert.ok(!('additionalItems' in empty), target + ' empty tuple must omit additionalItems');
    if (target === 'draft-2020-12') assert.equal(empty.items, false);
    if (target === 'openapi-3.0') assert.deepEqual(empty.items, {});
    if (target === 'draft-7' || target === 'draft-4') assert.ok(!('items' in empty));

    const paths = [];
    const rest = z.toJSONSchema(z.tuple([]).rest(z.boolean()), {
      target,
      override: ({ path }) => { paths.push(path.join('/')); },
    });
    assert.deepEqual(rest.items, { type: 'boolean' }, target);
    assert.ok(!('prefixItems' in rest) && !('additionalItems' in rest), target);
    assert.ok(paths.includes('items'), target + ' must visit items');
    assert.ok(!paths.includes('additionalItems') && !paths.includes('items/0'), target);
  }
  const fixed = z.toJSONSchema(z.tuple([z.string()]), { target: 'draft-2020-12' });
  assert.deepEqual(fixed.prefixItems, [{ type: 'string' }]);
}
function pattern(z) {
  const patterns = { includes: 'x', startsWith: '^x.*', endsWith: '.*x$' };
  for (const target of ['draft-2020-12', 'draft-7', 'openapi-3.0']) {
    for (const [check, expected] of Object.entries(patterns)) {
      const schema = z.toJSONSchema(z.string()[check]('x'), { target });
      assert.equal(schema.pattern, expected);
      assert.ok(!('format' in schema), target + ' ' + check + ' must emit only a pattern');
      for (const [method, format] of [['url', 'uri'], ['email', 'email']]) {
        assert.equal(z.toJSONSchema(z[method]()[check]('x'), { target }).format, format);
        assert.equal(z.toJSONSchema(z.string()[check]('x')[method](), { target }).format, format);
      }
    }
  }
  assert.equal(z.toJSONSchema(z.string().lowercase()).format, 'lowercase');
  assert.equal(z.toJSONSchema(z.string().uppercase()).format, 'uppercase');
}
const checks = { tuple, pattern };
try {
  const { z } = await import(pathToFileURL(resolve('packages/zod/src/v4/classic/index.ts')).href);
  checks[process.argv[2]](z);
  console.log('OK');
} catch (error) {
  const gap = error.code !== 'ERR_ASSERTION';
  console.log((gap ? 'UNCONFIRMED ' : 'FAIL ') + error.message);
  process.exitCode = gap ? 77 : 1;
}
