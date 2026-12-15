import assert from 'node:assert/strict'
import { readFile } from 'node:fs/promises'
import test from 'node:test'

const siteOrigin = 'https://playmakersportsanalytics.com'
const publicDir = new URL('../public/', import.meta.url)
// Amplify's documented single-page-app rewrite sends every other extension to index.html.
const servedExtensions = new Set(['css', 'gif', 'ico', 'jpg', 'js', 'png', 'txt', 'svg', 'woff', 'woff2', 'ttf', 'map', 'json', 'webp'])
const pngSignature = Buffer.from([0x89, 0x50, 0x4e, 0x47, 0x0d, 0x0a, 0x1a, 0x0a])

const html = await readFile(new URL('../index.html', import.meta.url), 'utf8')
const tags = (name) => [...html.matchAll(new RegExp(`<${name}\\s[^>]*>`, 'g'))].map(([tag]) =>
  Object.fromEntries([...tag.matchAll(/([\w:-]+)="([^"]*)"/g)].map(([, key, value]) => [key, value])))
const metas = tags('meta')
const links = tags('link')
const meta = (key) => metas.find((tag) => tag.property === key || tag.name === key)?.content

async function publicFile(urlPath) {
  assert.ok(urlPath.startsWith('/'), `${urlPath} must be root-relative`)
  const extension = urlPath.split('.').pop()
  assert.ok(servedExtensions.has(extension), `${urlPath} would be rewritten to index.html`)
  return readFile(new URL(urlPath.slice(1), publicDir))
}

function imageInfo(bytes) {
  if (bytes.subarray(0, 8).equals(pngSignature)) {
    return { type: 'image/png', width: bytes.readUInt32BE(16), height: bytes.readUInt32BE(20), colorType: bytes[25] }
  }
  if (bytes[0] === 0xff && bytes[1] === 0xd8) {
    for (let offset = 2; offset + 9 < bytes.length; offset += 2 + bytes.readUInt16BE(offset + 2)) {
      if (bytes[offset + 1] >= 0xc0 && bytes[offset + 1] <= 0xc2) {
        return { type: 'image/jpeg', width: bytes.readUInt16BE(offset + 7), height: bytes.readUInt16BE(offset + 5) }
      }
    }
  }
  throw new Error('Not a PNG or JPEG image')
}

test('link previews use an absolute JPEG or PNG that matches its declared type and size', async () => {
  for (const key of ['og:title', 'og:description', 'og:image:alt', 'twitter:title', 'twitter:description', 'twitter:image:alt']) {
    assert.ok(meta(key), `${key} is missing`)
  }
  const image = meta('og:image')
  assert.ok(image.startsWith(`${siteOrigin}/`), 'crawlers need an absolute image URL')
  assert.equal(meta('twitter:image'), image)
  assert.equal(meta('twitter:card'), 'summary_large_image')
  const bytes = await publicFile(image.slice(siteOrigin.length))
  const info = imageInfo(bytes)
  assert.equal(info.type, meta('og:image:type'))
  assert.deepEqual([info.width, info.height], [Number(meta('og:image:width')), Number(meta('og:image:height'))])
  assert.ok(bytes.length <= 300 * 1024, `preview image is ${bytes.length} bytes; WhatsApp skips large images`)
})

test('home-screen icons are PNGs at their declared sizes and touch icons are opaque', async () => {
  const manifest = JSON.parse(await publicFile('/manifest.json'))
  const icons = [
    ...links.filter((link) => link.rel === 'apple-touch-icon').map((link) => ({ src: link.href, sizes: link.sizes, opaque: true })),
    ...links.filter((link) => link.rel === 'icon' && link.type === 'image/png').map((link) => ({ src: link.href, sizes: link.sizes })),
    ...manifest.icons.map((icon) => ({ src: icon.src, sizes: icon.sizes })),
  ]
  assert.ok(icons.length >= 5, 'expected touch, favicon and manifest icons')
  for (const { src, sizes, opaque } of icons) {
    const info = imageInfo(await publicFile(src))
    assert.equal(info.type, 'image/png', src)
    assert.equal(`${info.width}x${info.height}`, sizes, src)
    // iOS fills transparent touch-icon pixels with black.
    if (opaque) assert.ok(![4, 6].includes(info.colorType), `${src} must not have an alpha channel`)
  }
})

test('favicon.ico holds every size the head advertises', async () => {
  const favicon = links.find((link) => link.href === '/favicon.ico')
  const bytes = await publicFile('/favicon.ico')
  assert.equal(bytes.readUInt16LE(2), 1, 'not an ICO resource')
  const sizes = Array.from({ length: bytes.readUInt16LE(4) }, (_, index) => bytes[6 + index * 16] || 256)
  assert.deepEqual(sizes, favicon.sizes.split(' ').map((size) => Number(size.split('x')[0])))
})

test('every local head link points at a static file Amplify serves directly', async () => {
  assert.ok(links.some((link) => link.rel === 'manifest'))
  for (const link of links) await publicFile(link.href)
})
