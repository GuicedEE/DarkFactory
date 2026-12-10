const { add } = require('./foo');

describe('foo', () => {
  it('adds numbers', () => {
    expect(add(2, 3)).toBe(5);
  });

  it('adds zero', () => {
    expect(add(7, 0)).toBe(7);
  });
});
