// Each bundle is one SVG path so the fine wireframe stays inexpensive to draw.
function strands(count, segment) {
  return Array.from({ length: count + 1 }, (_, index) => {
    const [x, y, endX, endY] = segment(index / count).map(n => Math.round(n * 10) / 10);
    return `M${x} ${y}L${endX} ${endY}`;
  }).join('');
}

function membrane() {
  const top = strands(58, t => [250 + 188*t, 70 + 114*t, 293 + 188*t, 50 + 114*t]);
  const side = strands(84, t => [438, 184 + 376*t, 481, 164 + 376*t]);
  const front = strands(64, t => [250 + 188*t, 70 + 114*t, 250 + 188*t, 446 + 114*t]);
  // The field tightens around the two admitted signals.
  const focus = y => strands(80, t => [250, 212 + 234*t, 372, y])
    + strands(48, t => [372, y, 438, 212 + 348*t])
    + strands(60, t => [250 + 188*t, 212, 372, y])
    + strands(60, t => [372, y, 250 + 188*t, 446 + 114*t]);
  return `<g stroke="#1036ff" fill="none">
    <path d="M250 70L293 50 481 164V540L438 560 250 446Z" fill="#ecf1ff" fill-opacity=".4"/>
    <path d="${top}" stroke-width="1.15"/>
    <path d="${side}" stroke-width="1.8"/>
    <path d="${front}" stroke="url(#aegis-thread)" stroke-width="1.4"/>
    <path d="${focus(330)}${focus(398)}" stroke-width=".77"
      stroke="url(#aegis-field)"/>
    <path d="M250 70L438 184V560M438 184L481 164M438 560L481 540" stroke-width="1.8"/>
  </g>`;
}

function signal(id, start, seconds, color) {
  return `<circle r="5" fill="${color}" stroke="white" stroke-width="2" opacity="0">
    <animateMotion begin="${start}s" dur="${seconds}s"><mpath href="#${id}"/></animateMotion>
    <animate attributeName="opacity" values="0;1;1;0" keyTimes="0;.05;.97;1"
      begin="${start}s" dur="${seconds}s"/>
  </circle>`;
}

function filterGraphic() {
  const moving = globalThis.matchMedia?.('(prefers-reduced-motion: no-preference)').matches;
  return `<svg xmlns="http://www.w3.org/2000/svg" width="100%"
    viewBox="0 0 740 610" preserveAspectRatio="xMidYMid meet" role="img"
    aria-label="Code, project files and blockchain events pass through the AEGIS review layer.">
    <defs>
      <pattern id="aegis-dots" width="18" height="18" patternUnits="userSpaceOnUse">
        <circle cx="7" cy="4" r=".83" fill="#bdccfb"/>
      </pattern>
      <linearGradient id="aegis-thread" x1="0" x2="0" y1="0" y2="1">
        <stop stop-color="#1036ff"/>
        <stop offset=".29" stop-color="#1036ff" stop-opacity=".85"/>
        <stop offset=".6" stop-color="#1036ff" stop-opacity=".13"/>
        <stop offset="1" stop-color="#1036ff"/>
      </linearGradient>
      <radialGradient id="aegis-field" gradientUnits="userSpaceOnUse" cx="372" cy="364" r="152">
        <stop stop-color="#1036ff" stop-opacity=".57"/>
        <stop offset=".62" stop-color="#1036ff" stop-opacity=".25"/>
        <stop offset="1" stop-color="#1036ff" stop-opacity="0"/>
      </radialGradient>
      <linearGradient id="aegis-reject">
        <stop stop-color="#7484a1"/>
        <stop offset=".4" stop-color="#ff5942"/>
      </linearGradient>
    </defs>
    <rect width="740" height="610" fill="white"/>
    <rect width="740" height="610" fill="url(#aegis-dots)"/>
    <g fill="none" stroke="#7998f5" stroke-dasharray="1.5 3" opacity=".8">
      <path d="M228 40 341 7V76L228 140V40L250 51M341 7 512 85V184L628 193V506L438 605V560
        M228 140 250 151M228 140V445L112 502 292 598 376 552M228 445 438 560M481 432 628 506
        M252 449V516L193 544M512 184V540L543 555M482 271 628 193M438 605 332 550"/>
    </g>
    <g fill="#173ba3">
      ${[[228,40],[228,140],[341,7],[512,85],[628,193],[628,506],[438,605],
        [112,502],[292,598],[193,544],[228,445],[512,540],[543,555]]
        .map(([x,y]) => `<circle cx="${x}" cy="${y}" r="1.8"/>`).join('')}
    </g>
    <g stroke="#071338" fill="white" stroke-width="2.7" stroke-linejoin="round">
      <rect x="14" y="186" width="55" height="37" rx="4"/>
      <path d="m33 197-9 7 9 7m17-14 9 7-9 7m-6-18-5 22" fill="none"/>
      <path d="M14 328V298Q14 293 19 293H34Q37 293 41 300H64Q69 300 69 305V328Q69 333 64 333H19Q14 333 14 328Z"/>
      <path d="m42 390 23 13v26l-23 13-23-13v-26Z M19 403l23 13 23-13m-23 13v26m-12-45 23 13v10"/>
    </g>
    ${membrane()}
    <g stroke="#1036ff" stroke-width="3" stroke-linecap="round" fill="none">
      <path id="aegis-files" d="M86 314C163 314 152 334 218 334L372 330 481 332H699"/>
      <path id="aegis-chain" d="M86 418C165 418 157 398 225 398H372L481 414H699"/>
      <path class="trace trace-project" pathLength="1" d="M86 314C163 314 152 334 218 334L372 330 481 332H699"/>
      <path class="trace trace-chain" pathLength="1" d="M86 418C165 418 157 398 225 398H372L481 414H699"/>
      <path d="M691 324l8 8-8 8M691 406l8 8-8 8"/>
      <path stroke="#7484a1" d="M86 204C125 204 140 203 161 215"/>
      <path stroke="url(#aegis-reject)" stroke-width="4" stroke-dasharray="1 9"
        id="aegis-code" d="M161 215C184 227 194 235 231 235H348"/>
      <circle cx="348" cy="235" r="8.5" stroke="#ff5942" stroke-width="3.5" fill="white"/>
    </g>
    ${moving ? signal('aegis-files', .1, 2.8, '#1036ff') +
      signal('aegis-chain', 1.1, 2.8, '#1036ff') +
      signal('aegis-code', .7, 1, '#ff5942') : ''}
  </svg>`;
}
