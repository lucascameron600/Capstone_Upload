import pandas as pd
import numpy as np
import seaborn as sea
import matplotlib.pyplot as plt
from aquarel import load_theme
from filterdata1 import keep_dates
import VARIABLES


def main():
    all_resp_23_26 = pd.read_parquet(VARIABLES.POST_ET_CAD_PARQ)
    print(f'{len(all_resp_23_26):,} rows extracted from parq  ')

    engine_mask = (all_resp_23_26['is_code3'] & all_resp_23_26['unit_type'].isin(['ENGINE']))
    clean = all_resp_23_26[engine_mask]

    print(clean.describe().T)
    print(clean.head(9).T)
    print(clean.tail(9).T)


    #kde_sidebyside_vis_covid(clean, "all transport unit", "SF Transport Units")
    #plot_multi_hist(clean, "Response Intervals, transporting units, Code 3 only")
    #plot_hist(clean['total_response_seconds'], 'Total_response_seconds, transport only, code 3')
    #kde_by_station(clean, station_col='station_area', title='stations_suppression')
    #boxplot_by_engine(clean, station_col='unit_id', title='Per engine travel time all calls')
    #turnout_vs_idle(clean, title='Turnout vs ideltime, code 3 engines')
    turnout_by_quarter(clean, title='Turnout by quarter, all code 3 engines')

    table = pd.read_parquet(VARIABLES.STAN_TABLE_PARQ)
    turnout_by_quarter(table, title='Turnout by quarter, model trips')
    travel_ratio_by_hour(table, title='Travel vs OSRM by hour, model trips')

    table['ratio'] = table['travel_time_seconds'] / table['osrm_seconds']
    table['year'] = table['dispatch_time'].dt.year
    by_station = table[table['year'].between(2023, 2025)].groupby(['home_station', 'year'])['ratio'].median().unstack('year')
    by_station['change'] = by_station[2025] - by_station[2023]
    print(by_station.sort_values('change').round(3).to_string())

    s1 = table[table['home_station'] == 1].copy()
    s1['ratio'] = s1['travel_time_seconds'] / s1['osrm_seconds']
    s1['quarter'] = s1['dispatch_time'].dt.to_period('Q')
    s1['heading'] = np.where(s1['call_longitude'] > s1['station_longitude'], 'east', 'west')
    print(s1.groupby(['quarter', 'heading'])['ratio'].median().unstack('heading').round(3))

    calls = pd.read_parquet(VARIABLES.POST_ET_CAD_PARQ)
    c3 = calls[calls['is_code3'] & calls['unit_type'].isin(['ENGINE', 'TRUCK', 'MEDIC', 'PRIVATE'])].copy()
    c3['year'] = c3['dispatch_time'].dt.year
    t = c3[c3['year'].between(2023, 2025)].groupby(['unit_type', 'year'])['travel_time_seconds'].median().unstack('year')
    t['pct_change'] = 100 * (t[2025] / t[2023] - 1)
    print(t.round(1))

    calls = pd.read_parquet(VARIABLES.POST_ET_CAD_PARQ)
    c3 = calls[calls['is_code3'] & calls['unit_type'].isin(['ENGINE', 'TRUCK'])].copy()
    c3['station'] = c3['unit_id'].str.extract(r'(\d+)', expand=False)
    cols = ['incident_id', 'station', 'dispatch_time', 'travel_time_seconds']
    both = c3[c3['unit_type'] == 'ENGINE'][cols].merge(c3[c3['unit_type'] == 'TRUCK'][cols], on=['incident_id', 'station'], suffixes=('_engine', '_truck'))
    both = both[(both['dispatch_time_engine'] - both['dispatch_time_truck']).abs() < pd.Timedelta(seconds=30)]   #sent together
    both['gap'] = both['travel_time_seconds_engine'] - both['travel_time_seconds_truck']
    both['year'] = both['dispatch_time_engine'].dt.year
    print(both[both['year'].between(2023, 2025)].groupby('year')['gap'].agg(['median', 'mean', 'size']).round(1))

    both = both[both['year'].between(2023, 2025)]
    print(both.groupby('year')['gap'].lt(0).mean().round(3))   #share of trips where the engine beat the truck
    by_st = both.groupby(['station', 'year'])['gap'].median().unstack('year')
    print((by_st[2025] - by_st[2023]).sort_values().round(1))   #which stations' engines lost ground
    #ambulance_mask = (all_resp_23_26['is_transport'] & all_resp_23_26['is_code3'])
    #ambulances = all_resp_23_26[ambulance_mask]
    #boxplot_by_neighborhood(ambulances, title='ambulance response time by neighborhood code 3')


#------------------------------------------------------
#-----------------PLOTTING_FUNCS-----------------------
#------------------------------------------------------
def plot_hist(series, title=""):
    s1 = np.log(series)
    fig, (ax1, ax2) = plt.subplots(1,2, figsize=(12,4))
    s1.plot(kind='hist', bins=200, ax=ax1)

    # Add labels and show the plot
    ax1.set_title(title)
    ax1.axvline(s1.median(), color='red')
    ax1.axvline(s1.mean(), color='tomato', linestyle='--')
    ax1.set_xlabel('Seconds(Log Transformed)')
    ax1.set_ylabel('Frequency')

   #_________________________________

    series.plot(kind='hist', bins=200, ax=ax2)

    ax2.set_title(title)
    ax2.axvline(series.median(), color='red')
    ax2.axvline(series.mean(), color='tomato', linestyle='--')
    ax2.set_xlabel('Seconds')
    ax2.set_ylabel('Frequency')

    fig.savefig(f"{title}.png", dpi=300)
    plt.close(fig)

##
def plot_multi_hist(dataframe, title=""):

    cols = ["alarm_handling_seconds", "turnout_seconds", "travel_time_seconds", "total_response_seconds", "response_from_alarm_seconds", "commit_seconds"]

    theme = load_theme('umbra_dark')
    theme.apply()

    fig, axes = plt.subplots(2, 3, figsize=(18, 10))

    bins = np.arange(0, 5000 + 15, 15) #arbitrary 15min bin length, switch for data inspection
    for column, ax in zip(cols, axes.flat):
        dataframe[column].plot(kind='hist', bins=bins, ax=ax)
        ax.set_title(f"{column} n={dataframe[column].notna().sum(): }")
        ax.set_xlim(0,3000)
        ax.set_xlabel('Seconds')
        ax.set_ylabel('Frequency')

    fig.suptitle(title)
    plt.xlim(0,5000)
    fig.tight_layout()
    fig.savefig(f"{title}.png", dpi=300)
    plt.close(fig)
    theme.apply_transforms()


#The shape of probability distribution normalized so every kde has 1 under its curve
def kde_sidebyside_vis_covid(dataframe, describe='', title=''):
    theme = load_theme('umbra_dark')
    theme.apply()

    #mean_val = df1['travel_time_seconds'].mean()
    #median_val = df1['travel_time_seconds'].median()

    df1 = keep_dates(dataframe, start_date='2019-03-01', end_date='2020-02-01').copy()
    df2 = keep_dates(dataframe, start_date='2020-03-01', end_date='2021-02-01').copy()
    df3 = keep_dates(dataframe, start_date='2022-03-01', end_date='2023-02-01').copy()

    df1['year group'] = (f"Mar-Feb 2019-2020 (pre-shelter in place) {describe} responses (n={len(df1)}) to 911 calls")
    df2['year group'] = (f"Mar-Feb 2020-2021 (shelter in place) {describe} responses (n={len(df2)}) to 911 calls")
    df3['year group'] = (f"Mar-Feb 2022-2023 (post-shelter in place) {describe} responses (n={len(df3)}) to 911 calls")
    combined_df = pd.concat([df1, df2, df3], ignore_index=True) #seaborn is weird so i need to reset indexes

    fig, ax = plt.subplots(figsize=(12, 7))

    #a single kde plot showing both density distributions over travel time in seconds
    #common_norm set to 0 so volume changes dont influence the "shape" of the distribution
    sea.kdeplot(data=combined_df, x='travel_time_seconds', hue='year group', common_norm=False, fill=True, alpha=0.20, cut=0, ax=ax)
    #ax.axvline(mean_val, color='red', linestyle='--')
    #ax.axvline(median_val, color='red')


    ax.set_xlim(0, 2000)
    ax.set_xlabel("Travel Time Seconds(clipped to 1-2000s to control outlier stamps)")
    ax.set_ylabel("Probability Density")
    ax.set_title(f'{title}, Lights and Sirens Travel Time To 911 Scene')
    fig.savefig("covid_before_after_SFFD_transporting_units_travel_time_to_call.png", dpi = 300)
    plt.close(fig)
    theme.apply_transforms()


def boxplot_by_engine(dataframe, station_col=None, title=''):

    theme = load_theme('umbra_dark')
    theme.apply()

    dataframe[station_col] = dataframe[station_col].astype(str)

    dataframe = dataframe[dataframe[station_col] != 'E84']
    dataframe['engine'] = dataframe[station_col] + " (n=" + dataframe[station_col].map(dataframe[station_col].value_counts()).astype(str) + ")"
    order = dataframe.groupby('engine')['travel_time_seconds'].median().sort_values().index # better vis, lowest to highest median

    fig, ax = plt.subplots(figsize=(10, 14))

    # whiskers go from the 10 to the 90 percentile, outlier dots hidden
    sea.boxplot(data=dataframe, x='travel_time_seconds', y='engine', order=order, whis=(10, 90), showfliers=False, ax=ax)

    ax.axvline(dataframe['travel_time_seconds'].median(), color='red')
    #ax.set_xlim(0, 750)
    ax.set_xlabel("Travel Time Seconds (whiskers 10th-90th percentile)")
    ax.set_ylabel("Engine")
    ax.set_title(title)
    plt.tight_layout()
    theme.apply_transforms()
    fig.savefig(f"{title}.png", dpi=300)
    plt.close(fig)

def boxplot_by_neighborhood(dataframe, area_col='neighborhood', time_col='total_response_seconds', title=''):

    theme = load_theme('umbra_dark')
    theme.apply()

    df = dataframe.dropna(subset=[area_col, time_col]).copy()
    df[area_col] = df[area_col].astype(str)
    df['area'] = df[area_col] + " (n=" + df[area_col].map(df[area_col].value_counts()).astype(str) + ")"
    order = df.groupby('area')[time_col].median().sort_values().index #fastest to slowest

    fig, ax = plt.subplots(figsize=(10, 14))

    #whiskers go from the 10th to the 90th percentile
    sea.boxplot(data=df, x=time_col, y='area', order=order, whis=(10, 90), showfliers=False, ax=ax)

    ax.axvline(df[time_col].median(), color='red')
    ax.set_xlabel(f"{time_col} (whiskers 10th-90th percentile)")
    ax.set_ylabel("")
    ax.set_title(title)
    plt.tight_layout()
    theme.apply_transforms()
    fig.savefig(f"{title}.png", dpi=300)
    plt.close(fig)


def turnout_vs_idle(dataframe, title=''):
    #crews dispatched right after clearing a call are usually still in the rig, so their turnout is near zero
    theme = load_theme('umbra_dark')
    theme.apply()

    df = dataframe.dropna(subset=['idle_seconds', 'turnout_seconds'])[['idle_seconds', 'turnout_seconds']]
    #just cleared the station
    just_cleared = df[df['idle_seconds'].between(0, 300, inclusive='left')]

    #had time to get home
    long_idle = df[df['idle_seconds'] > 3600]

    groups = pd.concat([
        just_cleared.assign(idle_group=f"just cleared (< 5 min idle) (n={len(just_cleared):,})"), long_idle.assign(idle_group=f"long idle (> 60 min) (n={len(long_idle):,})"),
        ], ignore_index=True)

    fig, ax = plt.subplots(figsize=(12, 7))

    #common_norm off so group size doesnt change the shape
    sea.kdeplot(data=groups, x='turnout_seconds', hue='idle_group', common_norm=False, fill=True, alpha=0.20, cut=0, ax=ax)
    ax.axvline(20, color='red', linestyle='--')  ## MIN_TURNOUT_SECONDS cutoff
    ax.set_xlim(0, 240)
    ax.set_xlabel('Turnout Seconds')
    ax.set_ylabel('Probability Density')
    ax.set_title(title)

    plt.tight_layout()
    theme.apply_transforms()
    fig.savefig(f"{title}.png", dpi=300)
    plt.close(fig)

def turnout_by_quarter(dataframe, title=''):
    #did crews get slower to roll? median and 90th pct turnout per quarter, day vs night
    theme = load_theme('umbra_dark')
    theme.apply()

    df = dataframe.dropna(subset=['dispatch_time', 'turnout_seconds']).copy()
    df['quarter'] = df['dispatch_time'].dt.to_period('Q').astype(str)
    hour = df['dispatch_time'].dt.hour
    df['shift'] = np.where((hour >= 22) | (hour < 6), 'night (22-06)', 'day')   #same night as the stan model

    per_q = df.groupby(['shift', 'quarter'])['turnout_seconds'].agg(median='median', p90=lambda s: s.quantile(0.9)).reset_index()

    fig, ax = plt.subplots(figsize=(12, 6))
    for shift, g in per_q.groupby('shift'):
        line, = ax.plot(g['quarter'], g['median'], marker='o', label=f'{shift} median')
        ax.plot(g['quarter'], g['p90'], linestyle='--', color=line.get_color(), label=f'{shift} 90th percentile')

    ax.set_xlabel('Quarter (dispatch time)')
    ax.set_ylabel('Turnout seconds')
    ax.set_title(f'{title} (n={len(df):,})')
    ax.legend()
    ax.tick_params(axis='x', rotation=45)
    plt.tight_layout()
    theme.apply_transforms()
    fig.savefig(f"{title}.png", dpi=300)
    plt.close(fig)

def travel_ratio_by_hour(dataframe, title=''):
    #actual travel / osrm free-flow travel by hour, one line per year. traffic shows up as a rush hour bump
    theme = load_theme('umbra_dark')
    theme.apply()

    df = dataframe[dataframe['osrm_seconds'] > 0].dropna(subset=['dispatch_time', 'travel_time_seconds']).copy()
    df['ratio'] = df['travel_time_seconds'] / df['osrm_seconds']
    df['year'] = df['dispatch_time'].dt.year
    df['hour'] = df['dispatch_time'].dt.hour

    per_h = df.groupby(['year', 'hour'])['ratio'].median().unstack('year')

    fig, ax = plt.subplots(figsize=(12, 6))
    per_h.plot(ax=ax, marker='o')
    ax.set_xticks(range(24))
    ax.set_xlabel('Hour of day (dispatch time)')
    ax.set_ylabel('Median of actual travel / OSRM travel')
    ax.set_title(f'{title} (n={len(df):,})')
    plt.tight_layout()
    theme.apply_transforms()
    fig.savefig(f"{title}.png", dpi=300)
    plt.close(fig)

if __name__ == '__main__':
    main()
