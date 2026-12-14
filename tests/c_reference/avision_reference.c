/* SPDX-License-Identifier: GPL-2.0-or-later
 * Test harness only: routines copied verbatim from SANE backend/avision.c
 * (sane-project/backends, master as of 2026-12-13) to check the Python
 * port byte for byte. Not part of the tool. */
/* harness: original SANE avision.c routines, extracted verbatim */
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <stdint.h>
#include <math.h>
#define DBG(level, ...) do {} while (0)
#define SANE_TRUE 1
#define SANE_FALSE 0
typedef int SANE_Bool;
typedef struct { int inquiry_max_shading_target; } Avision_Device;
typedef struct { Avision_Device* hw; } Avision_Scanner;
#define INVALID_WHITE_SHADING   0x0000
#define DEFAULT_WHITE_SHADING   0xFFF0
#define MAX_WHITE_SHADING       0xFFFF
#define WHITE_MAP_RANGE         0x4FFF
#define INVALID_DARK_SHADING    0xFFFF
#define DEFAULT_DARK_SHADING    0x0000
static SANE_Bool static_calib_list[3] = { 0, 0, 0 };
typedef struct calibration_format
{
  uint16_t pixel_per_line;
  uint8_t bytes_per_channel;
  uint8_t lines;
  uint8_t flags;
  uint8_t ability1;
  uint8_t r_gain;
  uint8_t g_gain;
  uint8_t b_gain;
  uint16_t r_shading_target;
  uint16_t g_shading_target;
  uint16_t b_shading_target;
  uint16_t r_dark_shading_target;
  uint16_t g_dark_shading_target;
  uint16_t b_dark_shading_target;

  /* not returned but useful in some places */
  uint8_t channels;
} calibration_format;
typedef struct acceleration_info
{
  uint16_t total_steps;
  uint16_t stable_steps;
  uint32_t table_units;
  uint32_t base_units;
  uint16_t start_speed;
  uint16_t target_speed;
  uint8_t ability;
  uint8_t table_count;
  uint8_t reserved[6];
} acceleration_info;
#define set_double(var,val) var[0] = (uint8_t) (((val) >> 8) & 0xff);  \
                            var[1] = (uint8_t) (((val)     ) & 0xff)

#define set_triple(var,val) var[0] = (uint8_t) (((val) >> 16) & 0xff); \
                            var[1] = (uint8_t) (((val) >> 8 ) & 0xff); \
                            var[2] = (uint8_t) (((val)      ) & 0xff)

#define set_quad(var,val)   var[0] = (uint8_t) (((val) >> 24) & 0xff); \
                            var[1] = (uint8_t) (((val) >> 16) & 0xff); \
                            var[2] = (uint8_t) (((val) >> 8 ) & 0xff); \
                            var[3] = (uint8_t) (((val)      ) & 0xff)

#define get_double(var) ((*var << 8) + *(var + 1))

#define get_triple(var) ((*var << 16) + \
                         (*(var + 1) << 8) + *(var + 2))

#define get_quad(var)   ((*var << 24) + \
                         (*(var + 1) << 16) + \
                         (*(var + 2) << 8) + *(var + 3))

/* set/get Avision lowended (little-endian) shading data */
#define set_double_le(var,val) var[0] = (uint8_t) (((val)     ) & 0xff);  \
                               var[1] = (uint8_t) (((val) >> 8) & 0xff)

#define get_double_le(var) ((uint16_t) ((*(var + 1) << 8) + *(var)))
#define BIT(n, p) ((n & (1 << p)) ? 1 : 0)
static uint16_t
bubble_sort (uint8_t* sort_data, size_t count)
{
  size_t i, j, limit, k;
  double sum = 0.0;

  limit = count / 3;

  for (i = 0; i < limit; ++i)
    {
      uint16_t ti = 0;
      uint16_t tj = 0;

      for (j = (i + 1); j < count; ++j)
	{
	  ti = (uint16_t) get_double ((sort_data + i*2));
	  tj = (uint16_t) get_double ((sort_data + j*2));

	  if (ti > tj) {
	    set_double ((sort_data + i*2), tj);
	    set_double ((sort_data + j*2), ti);
	  }
	}
    }

  for (k = 0, i = limit; i < count; ++i) {
    sum += get_double ((sort_data + i*2));
    ++ k;
  }

  /* DBG (7, "bubble_sort: %d values for average\n", k); */

  if (k > 0) /* if avg to compute */
    return (uint16_t) (sum /(double) k);
  else
    return (uint16_t) (sum); /* always zero? */
}

static uint8_t*
sort_and_average (struct calibration_format* format, uint8_t* data)
{
  const size_t elements_per_line = format->pixel_per_line * format->channels;
  const size_t stride = format->bytes_per_channel * elements_per_line;
  size_t i, line;

  uint8_t *sort_data, *avg_data;

  DBG (1, "sort_and_average:\n");

  if (!format || !data)
    return NULL;

  sort_data = malloc (format->lines * 2);
  if (!sort_data)
    return NULL;

  avg_data = malloc (elements_per_line * 2);
  if (!avg_data) {
    free (sort_data);
    return NULL;
  }

  /* for each pixel */
  for (i = 0; i < elements_per_line; ++ i)
    {
      uint8_t* ptr1 = data + i * format->bytes_per_channel;
      uint16_t temp;

      /* copy all lines for pixel i into the linear array sort_data */
      for (line = 0; line < format->lines; ++ line) {
	uint8_t* ptr2 = ptr1 + line * stride; /* pixel */

	if (format->bytes_per_channel == 1)
	  temp = 0xffff * *ptr2 / 255;
	else
	  temp = get_double_le (ptr2);	  /* little-endian! */
	set_double ((sort_data + line*2), temp); /* store big-endian */
	/* DBG (7, "ReneR to sort: %x\n", temp); */
      }

      temp = bubble_sort (sort_data, format->lines);
      /* DBG (7, "ReneR averaged: %x\n", temp); */
      set_double ((avg_data + i*2), temp); /* store big-endian */
    }

  free ((void *) sort_data);
  return avg_data;
}

static void
compute_dark_shading_data (Avision_Scanner* s,
			   struct calibration_format* format, uint8_t* data)
{
  uint16_t map_value = DEFAULT_DARK_SHADING;
  uint16_t rgb_map_value[3];

  int elements_per_line, i;

  DBG (3, "compute_dark_shading_data:\n");

  if (s->hw->inquiry_max_shading_target != INVALID_DARK_SHADING)
    map_value = (uint16_t) (s->hw->inquiry_max_shading_target << 8);

  rgb_map_value[0] = format->r_dark_shading_target;
  rgb_map_value[1] = format->g_dark_shading_target;
  rgb_map_value[2] = format->b_dark_shading_target;

  for (i = 0; i < format->channels; ++i) {
    if (rgb_map_value[i] == INVALID_DARK_SHADING)
      rgb_map_value[i] = map_value;
  }

  if (format->channels == 1) {
    /* set to green, TODO: should depend on color drop-out and true-gray -ReneR */
    rgb_map_value[0] = rgb_map_value[1] = rgb_map_value[2] = rgb_map_value[1];
  }

  elements_per_line = format->pixel_per_line * format->channels;

  /* Check line interleave or pixel interleave. */
  /* It seems no ASIC use line interleave right now. */
  /* Avision SCSI protocol document has bad description. */
  for (i = 0; i < elements_per_line; ++i)
    {
      uint16_t tmp_data = (uint16_t) get_double_le((data + i*2));
      if (tmp_data > rgb_map_value[i % 3]) {
	set_double ((data + i*2), tmp_data - rgb_map_value[i % 3]);
      }
      else {
	set_double ((data + i*2), 0);
      }
    }
}

static void
compute_white_shading_data (Avision_Scanner* s,
			    struct calibration_format* format, uint8_t* data)
{
  int i;
  uint16_t inquiry_mst = DEFAULT_WHITE_SHADING;
  uint16_t mst[3];

  int elements_per_line = format->pixel_per_line * format->channels;

  /* debug counter */
  int values_invalid = 0;
  int values_limitted = 0;

  DBG (3, "compute_white_shading_data:\n");

  if (s->hw->inquiry_max_shading_target != INVALID_WHITE_SHADING)
    inquiry_mst = (uint16_t) (s->hw->inquiry_max_shading_target << 4);

  mst[0] = format->r_shading_target;
  mst[1] = format->g_shading_target;
  mst[2] = format->b_shading_target;

  for (i = 0; i < 3; ++i) {
    if (mst[i] == INVALID_WHITE_SHADING) /* mst[i] > MAX_WHITE_SHADING) */  {
      DBG (3, "compute_white_shading_data: target %d invalid (%x) using inquiry (%x)\n",
	   i, mst[i], inquiry_mst);
      mst[i] = inquiry_mst;
    }
    /* some firmware versions seems to return the bytes swapped? */
    else if (mst[i] < 0x110) {
      uint8_t* swap_mst = (uint8_t*) &mst[i];
      uint8_t low_nibble_mst = swap_mst [0];
      swap_mst [0] = swap_mst[1];
      swap_mst [1] = low_nibble_mst;

      DBG (3, "compute_white_shading_data: target %d: bytes swapped.\n", i);
    }
    if (mst[i] < DEFAULT_WHITE_SHADING / 2) {
      DBG (3, "compute_white_shading_data: target %d: too low (%d) using default (%d).\n",
	   i, mst[i], DEFAULT_WHITE_SHADING);
      mst[i] = DEFAULT_WHITE_SHADING;
    }
    else
      DBG (3, "compute_white_shading_data: target %d: %x\n", i, mst[0]);
  }

  /* some Avision example code was present here until SANE/Avision
   * BUILD 57. */

  if (format->channels == 1) {
    /* set to green, TODO: should depend on color drop-out and true-gray -ReneR */
    mst[0] = mst[1] = mst[2] = mst[1];
  }

  /* calculate calibration data */
  for (i = 0; i < elements_per_line; ++ i)
    {
      int result;
      /* calculate calibration value for pixel i */
      uint16_t tmp_data = (uint16_t) get_double((data + i*2));

      if (tmp_data == INVALID_WHITE_SHADING) {
       	tmp_data = DEFAULT_WHITE_SHADING;
	++ values_invalid;
      }

      result = (int) ( (int)mst[i % 3] * WHITE_MAP_RANGE / (tmp_data + 0.5));

      /* sanity check for over-amplification, clipping */
      if (result > MAX_WHITE_SHADING) {
	result = WHITE_MAP_RANGE;
	++ values_limitted;
      }

      /* for visual debugging ... */
      if (static_calib_list [i % 3] == SANE_TRUE)
	result = 0xA000;

      /* the output to the scanner will be 16 bit little endian again */
      set_double_le ((data + i*2), result);
    }
  DBG (3, "compute_white_shading_data: %d invalid, %d limited\n",
       values_invalid, values_limitted);
}

/* old_r_calibration was here until SANE/Avision BUILD 90 */
static double
brightness_contrast_func (double brightness, double contrast, double value)
{
  double nvalue;
  double power;

  /* apply brightness */
  if (brightness < 0.0)
    value = value * (1.0 + brightness);
  else
    value = value + ((1.0 - value) * brightness);

  /* apply contrast */
  if (contrast < 0.0)
    {
      if (value > 0.5)
	nvalue = 1.0 - value;
      else
	nvalue = value;
      if (nvalue < 0.0)
	nvalue = 0.0;
      nvalue = 0.5 * pow (nvalue * 2.0 , (double) (1.0 + contrast));
      if (value > 0.5)
	value = 1.0 - nvalue;
      else
	value = nvalue;
    }
  else
    {
      if (value > 0.5)
	nvalue = 1.0 - value;
      else
	nvalue = value;
      if (nvalue < 0.0)
	nvalue = 0.0;
      power = (contrast == 1.0) ? 127 : 1.0 / (1.0 - contrast);
      nvalue = 0.5 * pow (2.0 * nvalue, power);
      if (value > 0.5)
	value = 1.0 - nvalue;
      else
	value = nvalue;
    }
  return value;
}

enum { AV_THRESHOLDED, AV_DITHERED, AV_GRAYSCALE, AV_GRAYSCALE12, AV_GRAYSCALE16,
       AV_TRUECOLOR, AV_TRUECOLOR12, AV_TRUECOLOR16 };
static void gamma_orig (int c_mode, int gamma_table[4][256], size_t gamma_table_raw_size,
  size_t gamma_table_size, double brightness, double contrast, int invert_table,
  int color, uint8_t* gamma_data)
{
  size_t gamma_values = gamma_table_size / 256;
  size_t i, j, k; double v1, v2;

      i = 0; /* big table index */
      for (j = 0; j < 256; ++ j) /* little table index */
	{
	  /* calculate mode dependent values v1 and v2
	   * v1 <- current value for table
	   * v2 <- next value for table (for interpolation)
	   */
	  switch (c_mode)
	    {
	    case AV_TRUECOLOR:
	    case AV_TRUECOLOR12:
	    case AV_TRUECOLOR16:
	      {
		v1 = (double) gamma_table [1 + color][j];
		if (j == 255)
		  v2 = (double) v1;
		else
		  v2 = (double) gamma_table [1 + color][j + 1];
	      }
	      break;
	    default:
	      /* for all other modes: */
	      {
		v1 = (double) gamma_table [0][j];
		if (j == 255)
		  v2 = (double) v1;
		else
		  v2 = (double) gamma_table [0][j + 1];
	      }
	    } /*end switch */

	  /* Emulate brightness and contrast (at least the Avision AV6[2,3]0
	   * as well as many others do not have a hardware implementation,
	   * --$. The function was taken from the GIMP source - maybe I'll
	   * optimize it in the future (when I have spare time). */

	  v1 /= 255;
	  v2 /= 255;

	  v1 = (brightness_contrast_func (brightness, contrast, v1) );
	  v2 = (brightness_contrast_func (brightness, contrast, v2) );

	  v1 *= 255;
	  v2 *= 255;

	  if (invert_table) {
	    v1 = 255 - v1;
	    v2 = 255 - v2;
	    if (v1 <= 0)
	      v1 = 0;
	    if (v2 <= 0)
	      v2 = 0;
	  }

          if (0) {
            /* Use some pointer-cast magic to use gamma_data as uint16 array
               and write as big-endian since values get swapped */
            ((uint16_t *)gamma_data) [i++] = (uint16_t)v1<<8;
          } else {
            /* interpolate gamma_values to gamma_data */
	    for (k = 0; k < gamma_values; ++ k, ++ i) {
	      gamma_data [i] = (uint8_t)
	        (((v1 * (double) (gamma_values - k)) + (v2 * (double) k) ) / (double) gamma_values);
	    }
          }

	}

      /* with AV_GAMMA_UINT16 only every second value is filled, so double i */
      if (0)
        i *= 2;

      /* fill the gamma table - (e.g.) if 11bit (old protocol) table */
      {
	size_t t_i = i-1;
	if (i < gamma_table_raw_size) {
	  DBG (4, "send_gamma: (old protocol) - filling the table.\n");
	  for ( ; i < gamma_table_raw_size; ++ i)
	    gamma_data [i] = gamma_data [t_i];
	}
      }

}
#define debug_print_hex_raw(...) do {} while (0)
static void accel_orig (struct acceleration_info accel_info, uint8_t* out)
{
  int i;
  uint8_t* table_data = calloc (accel_info.total_steps + 1000000, 1);
    /* construct the table - Warning: This code is derived from Avision
       sample code and is a bit scary! I have no idea why the scanner
       needs such a dumb table and also do not know /why/ it has to be
       constructed this way. "Works for me" -ReneR */
    {
      float low_lim = (float) 0.001;
      float up_lim  = 1.0;

      uint16_t accel_steps = (uint16_t) (accel_info.total_steps - accel_info.stable_steps + 1);

      /* acceleration ramp */
      while ((up_lim - low_lim) > 0.0001)
      {
	float mid = (up_lim + low_lim) / 2; /* accel rate */

	uint16_t now_count = accel_info.start_speed;

	uint16_t i = 0;

	float now_count_f = now_count;
	table_data [i++] = (uint8_t) accel_info.start_speed;

	while (now_count != accel_info.target_speed)
	  {
	    now_count_f = now_count_f - (now_count_f -
					 accel_info.target_speed) * mid;
	    now_count = (uint16_t)(now_count_f + 0.5);
	    table_data[i++] = (uint8_t) now_count;
	  }


	if (i == accel_steps)
	  break;
	if (i > accel_steps)
	  low_lim = mid;
	else
	  up_lim = mid;
      }

      /* fill stable steps */
      for (i = accel_steps; i < accel_info.total_steps; i++)
	  table_data [i] = table_data [i-1];

      debug_print_hex_raw (5, "send_acceleration_table: first pass:\n",
			   table_data, accel_info.total_steps);

      /* maybe post fix-up */
      {
	int add_count;

	/* count total steps in table */
	uint32_t table_total = 0;
	for (i = 0; i < accel_info.total_steps; i++)
	  table_total += table_data [i];

	i = 0;
	if (((table_total * accel_info.table_units) % accel_info.base_units) == 0)
	  add_count = 0;
	else
	  add_count = (int) ((accel_info.base_units -
                      ((table_total*accel_info.table_units) % accel_info.base_units))
	    / accel_info.table_units);

	/* add_count should not be bigger than 255 */
	if (add_count > 255) {
	  DBG (1, "send_acceleration_table: add_count limited, was: %d\n", add_count);
	  add_count = 255;
	}
	for (i = 0; i < accel_info.total_steps - 1 && add_count > 0; i++)
	  {
	    uint16_t temp_count = 255 - table_data [i];
	    temp_count = (uint16_t) (temp_count > add_count ? add_count : temp_count);

	    table_data [i] += (uint8_t) temp_count;
	    add_count -= temp_count;
	  }
      }
    }

    debug_print_hex_raw (5, "send_acceleration_table: fixed up:\n",
			 table_data, accel_info.total_steps);

    /* decrease all by one ... */
    for (i = 0; i < accel_info.total_steps; i++) {
      table_data[i]--;
    }
  memcpy (out, table_data, accel_info.total_steps);
  free (table_data);
}
static uint8_t* slurp (const char* f, size_t* n) {
  FILE* fp = fopen (f, "rb"); fseek (fp, 0, SEEK_END); *n = ftell (fp); rewind (fp);
  uint8_t* d = malloc (*n + 1); fread (d, 1, *n, fp); fclose (fp); return d; }
int main (int argc, char** argv)
{
  if (!strcmp (argv[1], "calib")) {
    /* argv: calib fmt.bin dark.bin|- white.bin max_shading_target color */
    size_t n; uint8_t* result = slurp (argv[2], &n);
    struct calibration_format f, *format = &f;
    int color = atoi (argv[6]);
    Avision_Device dev = { (int) strtol (argv[5], 0, 0) };
    Avision_Scanner sc = { &dev }, *s = &sc;
    uint8_t *dark_avg = 0, *white_avg;
    format->pixel_per_line = (uint16_t) get_double (&(result[0]));
    format->bytes_per_channel = result[2];
    format->lines = result[3];
    format->flags = result[4];
    format->ability1 = result[5];
    format->r_shading_target = (uint16_t) get_double (&(result[9]));
    format->g_shading_target = (uint16_t) get_double (&(result[11]));
    format->b_shading_target = (uint16_t) get_double (&(result[13]));
    format->r_dark_shading_target = (uint16_t) get_double (&(result[15]));
    format->g_dark_shading_target = (uint16_t) get_double (&(result[17]));
    format->b_dark_shading_target = (uint16_t) get_double (&(result[19]));
    if (color || (format->ability1 & 0x08)) { format->channels = 3; format->lines /= 3; }
    else format->channels = 1;
    if ((format->ability1 & 0x04) && strcmp (argv[3], "-")) {
      uint8_t* d = slurp (argv[3], &n);
      dark_avg = sort_and_average (format, d);
      compute_dark_shading_data (s, format, dark_avg);
    }
    uint8_t* w = slurp (argv[4], &n);
    white_avg = sort_and_average (format, w);
    /* normal_calibration (): verbatim */
    if (dark_avg) {
      int elements_per_line = format->pixel_per_line * format->channels;
      int i;
      for (i = 0; i < elements_per_line; ++ i) {
        white_avg[i] -= dark_avg[i];
      }
    }
    compute_white_shading_data (s, format, white_avg);
    /* set_calib_data (): verbatim merge */
    {
      const size_t elements_per_line = format->pixel_per_line * format->channels;
      size_t i;
      uint8_t* white_data = white_avg; uint8_t* dark_data = dark_avg;
      if (BIT (format->ability1, 2) && dark_data) {
        for (i = 0; i < elements_per_line; ++i) {
          uint16_t value_orig = (uint16_t) get_double_le (white_data + i*2);
          uint16_t value_new = value_orig;
          value_new &= 0xffc0;
          value_new |= (uint16_t) ((get_double_le (dark_data + i*2) >> 10) & 0x3f);
          set_double_le ((white_data + i*2), value_new);
        }
      }
      fwrite (white_data, 1, elements_per_line * 2, stdout);
    }
    return 0;
  }
  if (!strcmp (argv[1], "accel")) {
    struct acceleration_info a; memset (&a, 0, sizeof (a));
    a.total_steps = atoi (argv[2]); a.stable_steps = atoi (argv[3]);
    a.table_units = atoi (argv[4]); a.base_units = atoi (argv[5]);
    a.start_speed = atoi (argv[6]); a.target_speed = atoi (argv[7]);
    uint8_t* out = malloc (a.total_steps);
    accel_orig (a, out);
    fwrite (out, 1, a.total_steps, stdout);
    return 0;
  }
  if (!strcmp (argv[1], "gamma")) {
    /* gamma raw size gammaval brightness contrast c_mode invert */
    size_t raw = atoi (argv[2]), size = atoi (argv[3]);
    double gamma = atof (argv[4]);
    int gt[4][256], i, j;
    for (i = 0; i < 4; ++ i)
      for (j = 0; j < 256; ++ j)
        gt[i][j] = (int) (pow ((double) j / 255, 1. / gamma) * 255);
    uint8_t* out = calloc (raw, 1);
    gamma_orig (atoi (argv[7]), gt, raw, size, atof (argv[5]), atof (argv[6]),
                atoi (argv[8]), 0, out);
    fwrite (out, 1, raw, stdout);
    return 0;
  }
  return 1;
}
