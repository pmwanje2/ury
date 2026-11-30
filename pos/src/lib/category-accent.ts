const accents = ['border-teal-300', 'border-amber-300', 'border-violet-300', 'border-sky-300', 'border-rose-300'];

export function categoryAccentForCourse(course?: string): string {
  if (!course) return 'border-slate-300';
  let hash = 0;
  for (const character of course) {
    hash = (Math.imul(hash, 31) + character.charCodeAt(0)) >>> 0;
  }
  return accents[hash % accents.length];
}
