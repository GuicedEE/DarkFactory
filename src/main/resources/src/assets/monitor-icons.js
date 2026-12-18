import { registerIconLibrary } from '/webawesome/components/icon/library.js';
registerIconLibrary('default', {
    resolver(name, family, variant) {
        const folder = family === 'brands' ? 'brands' : 'sharp-duotone-regular';
        return '/fontawesome/' + encodeURIComponent(folder) + '/' + encodeURIComponent(name) + '.svg';
    },
    mutator(svg) {
        svg.setAttribute('fill', 'currentColor');
        const primary = svg.querySelector('.fa-primary');
        const secondary = svg.querySelector('.fa-secondary');
        if (primary) primary.style.fill = 'var(--fa-primary-color, var(--wa-color-green-50))';
        if (secondary) {
            secondary.style.fill = 'var(--fa-secondary-color, var(--wa-color-yellow-50))';
            secondary.style.opacity = 'var(--fa-secondary-opacity, 1)';
        }
    }
});
