// Looks icons up the way Ubuntu's top bar does: st_icons.js FOLDER NAME...
import St from 'gi://St';
const theme = new St.IconTheme();
theme.set_search_path([ARGV[0]]);
for (const name of ARGV.slice(1))
    print(name, theme.lookup_icon_for_scale(name, 16, 1, St.IconLookupFlags.GENERIC_FALLBACK)?.get_filename() ?? 'MISSING');
