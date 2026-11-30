using System.Net;
using System.Net.Http.Json;
using System.Text.Json;
using Microsoft.AspNetCore.Hosting;
using Microsoft.AspNetCore.Mvc.Testing;
using Microsoft.AspNetCore.TestHost;
using Microsoft.Extensions.Configuration;
using Microsoft.Extensions.DependencyInjection;
using SimGuard.CarrierMock.Release;

namespace SimGuard.CarrierMock.Tests;

// Demo days: usage.csv holds 90 days of the demo data plus 4 appended days
// (build-mock-data.sh --extra-usage), 94 days from 2025-01-01. Day 91 is 2025-04-01 and
// day 94 is 2025-04-04. The pointer must not stop at day 90, and must be able to hold
// before day 94 and release it later (docs/carrier-feed.md, Demo days).
public sealed class DemoDaysTests : IDisposable
{
    private const string AdminKey = "admin-key-0123456789abcdef";

    private readonly TestData _data = new(94);
    private readonly List<IDisposable> _factories = [];

    public void Dispose()
    {
        foreach (var f in _factories)
        {
            f.Dispose();
        }

        _data.Dispose();
    }

    private IReadOnlyList<DateOnly> Dates => Enumerable.Range(0, _data.Days).Select(d => TestData.FirstDate.AddDays(d)).ToList();

    private ReleaseState State(string startDay, string shift = "0") => new(
        ReleaseSettings.FromConfiguration(
            new ConfigurationBuilder().AddInMemoryCollection(new Dictionary<string, string?>
            {
                ["MOCK_START_DAY"] = startDay,
                ["MOCK_DATE_SHIFT_DAYS"] = shift,
                ["MOCK_STATE_FILE"] = _data.StateFile
            }).Build(), Dates),
        Dates, new FakeClock(new DateTimeOffset(2025, 6, 1, 21, 0, 0, TimeSpan.Zero)), new ListLogger());

    private HttpClient Client(string startDay, string shift = "0")
    {
        var factory = new WebApplicationFactory<Program>().WithWebHostBuilder(b =>
        {
            b.UseSetting("CarrierMock:DataDir", _data.Dir);
            b.UseSetting("CarrierMock:SessionsFile", Path.Combine(_data.Dir, "none.csv"));
            b.UseSetting("CarrierMock:Keys:CarrierA", TestData.KeyA);
            b.UseSetting("CarrierMock:Keys:CarrierB", TestData.KeyB);
            b.UseSetting("MOCK_START_DAY", startDay);
            b.UseSetting("MOCK_DATE_SHIFT_DAYS", shift);
            b.UseSetting("MOCK_SCHEDULER_ENABLED", "false");
            b.UseSetting("MOCK_STATE_FILE", _data.StateFile);
            b.UseSetting("MOCK_ADMIN_KEY", AdminKey);
            b.ConfigureTestServices(s => s.AddSingleton<TimeProvider>(new FakeClock(new DateTimeOffset(2025, 6, 1, 12, 0, 0, TimeSpan.Zero))));
        });

        _factories.Add(factory);
        return factory.CreateClient();
    }

    private static Task<HttpResponseMessage> Summary(HttpClient client, string date)
    {
        var request = new HttpRequestMessage(HttpMethod.Get, $"/v1/usage/summary?date={date}");
        request.Headers.Add("X-Api-Key", TestData.KeyA);
        return client.SendAsync(request);
    }

    private static Task<HttpResponseMessage> Admin(HttpClient client, string path, object? body = null)
    {
        var request = new HttpRequestMessage(HttpMethod.Post, path);
        request.Headers.Add("X-Admin-Key", AdminKey);

        if (body is not null)
        {
            request.Content = JsonContent.Create(body);
        }

        return client.SendAsync(request);
    }

    private static async Task<JsonElement> Json(HttpResponseMessage response) =>
        JsonDocument.Parse(await response.Content.ReadAsStringAsync()).RootElement;

    [Fact]
    public void The_pointer_passes_day_90_and_ends_at_the_last_appended_day()
    {
        var state = State("90");

        Assert.Equal(94, state.TotalDays);
        Assert.False(state.AtEnd);
        Assert.False(state.IsAvailable(new DateOnly(2025, 4, 1)));

        var day91 = state.ReleaseNext("manual");
        Assert.Equal(ReleaseStatuses.Released, day91.Status);
        Assert.Equal(new DateOnly(2025, 4, 1), day91.ReleasedThroughDate);
        Assert.Equal(3, day91.DaysLeft);

        state.ReleaseNext("manual");
        state.ReleaseNext("manual");
        var last = state.ReleaseNext("manual");
        Assert.Equal(ReleaseStatuses.Released, last.Status);
        Assert.Equal(94, last.ReleasedThroughDay);
        Assert.True(state.AtEnd);
        Assert.Equal(ReleaseStatuses.NoMoreDays, state.ReleaseNext("manual").Status);
        Assert.Equal(94, state.ReleasedThroughDay);
    }

    [Fact]
    public void Held_at_day_93_the_last_demo_day_is_not_available_until_it_is_released()
    {
        var state = State("93");

        Assert.True(state.IsAvailable(new DateOnly(2025, 4, 3)));
        Assert.False(state.IsAvailable(new DateOnly(2025, 4, 4)));
        Assert.False(state.AtEnd);

        state.ReleaseNext("manual");

        Assert.True(state.IsAvailable(new DateOnly(2025, 4, 4)));
        Assert.True(state.AtEnd);
    }

    [Fact]
    public void A_held_pointer_survives_a_restart_so_the_last_day_stays_hidden()
    {
        State("93").ReleaseNext("manual");   // day 94 released, saved to the state file
        var restarted = State("93");         // MOCK_START_DAY is not used again

        Assert.Equal(94, restarted.ReleasedThroughDay);

        restarted.Reset(93);

        Assert.False(State("90").IsAvailable(new DateOnly(2025, 4, 4)));   // the saved 93 wins over the start day
        Assert.Equal(93, State("90").ReleasedThroughDay);
    }

    [Fact]
    public async Task The_feed_answers_not_available_for_day_94_until_release_then_serves_it()
    {
        var client = Client("93");

        var day3 = await Summary(client, "2025-04-03");
        var held = await Summary(client, "2025-04-04");

        Assert.Equal(HttpStatusCode.OK, day3.StatusCode);
        Assert.Equal(2, (await Json(day3)).GetProperty("total").GetInt32());
        Assert.Equal(HttpStatusCode.NotFound, held.StatusCode);
        Assert.Equal("date_not_available", (await Json(held)).GetProperty("code").GetString());

        var release = await Json(await Admin(client, "/admin/release-next-day"));
        var served = await Summary(client, "2025-04-04");

        Assert.Equal("released", release.GetProperty("status").GetString());
        Assert.Equal(94, release.GetProperty("releasedThroughDay").GetInt32());
        Assert.Equal(HttpStatusCode.OK, served.StatusCode);
        Assert.Equal("2025-04-04", (await Json(served)).GetProperty("items")[0].GetProperty("date").GetString());

        var end = await Json(await Admin(client, "/admin/release-next-day"));
        Assert.Equal("no more days", end.GetProperty("status").GetString());
    }

    [Fact]
    public async Task With_a_date_shift_the_demo_days_are_served_a_whole_number_of_weeks_later()
    {
        var client = Client("93", "7");

        Assert.Equal(HttpStatusCode.OK, (await Summary(client, "2025-04-10")).StatusCode);        // day 93 (04-03) + 7
        Assert.Equal(HttpStatusCode.NotFound, (await Summary(client, "2025-04-11")).StatusCode);  // day 94 (04-04) + 7

        await Admin(client, "/admin/release-next-day");

        var served = await Summary(client, "2025-04-11");
        Assert.Equal(HttpStatusCode.OK, served.StatusCode);
        Assert.Equal("2025-04-11", (await Json(served)).GetProperty("items")[0].GetProperty("date").GetString());
    }

    [Fact]
    public async Task Reset_pointer_can_hold_at_day_90_and_release_all_four_demo_days_at_once()
    {
        var client = Client("90");

        Assert.Equal(HttpStatusCode.NotFound, (await Summary(client, "2025-04-01")).StatusCode);

        var all = await Json(await Admin(client, "/admin/reset-pointer", new { day = 94 }));

        Assert.Equal(94, all.GetProperty("releasedThroughDay").GetInt32());
        Assert.Equal("2025-04-04", all.GetProperty("releasedThroughDate").GetString());
        Assert.Equal(HttpStatusCode.OK, (await Summary(client, "2025-04-01")).StatusCode);
    }
}
